package smokescreen

// GEO link-check hard deadline protocol (design §6) and strict key ring
// format (design §6.4) for the controlled proxy.
//
// Protocol (mirrors backend/app/geo_monitoring/services/work_link_proxy_deadline.py):
//
//	header:      X-GEO-Link-Check-Deadline
//	format:      v1;<key_id>;<check_id>;<deadline_epoch_ms>;<signature_hex>
//	payload:     version + "\n" + key_id + "\n" + check_id + "\n" + deadline_epoch_ms
//	signature:   HMAC-SHA256, 64 lowercase hex chars
//	effective:   min(signedDeadline, receivedAt + hardTimeout)
//
// Parse and load failures only name the field and rule; no input value is
// ever echoed into an error, and secrets never appear in error text.

import (
	"bytes"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/ioutil"
	"net"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

const (
	// GeoDeadlineHeaderName is the request header carrying the signed absolute deadline.
	GeoDeadlineHeaderName = "X-GEO-Link-Check-Deadline"
	// GeoDeadlineProtocolVersion is the only supported protocol version.
	GeoDeadlineProtocolVersion = "v1"
	// GeoDeadlineHardTimeout is the maximum hard deadline window (design §6.3/§7.2).
	GeoDeadlineHardTimeout = 8 * time.Second

	geoDeadlineHeaderFields = 5
	geoKeyIDPattern         = "^[A-Za-z0-9._-]{1,32}\\z"
	geoCheckIDPattern       = "^[0-9a-f]{32}\\z"
	geoSigHexPattern        = "^[0-9a-f]{64}\\z"
	geoBase64URLPattern     = "^[A-Za-z0-9_-]+\\z"
	geoSecretBytes          = 32
	geoMaxKeys              = 2
)

var (
	geoKeyIDRegexp     = regexp.MustCompile(geoKeyIDPattern)
	geoCheckIDRegexp   = regexp.MustCompile(geoCheckIDPattern)
	geoSigHexRegexp    = regexp.MustCompile(geoSigHexPattern)
	geoBase64URLRegexp = regexp.MustCompile(geoBase64URLPattern)

	errGeoDuplicateJSONKey = errors.New("duplicate JSON key")
)

// GeoDeadlineRejectReason is a low-cardinality reason for rejecting a request
// based on the X-GEO-Link-Check-Deadline header (design §6.3).
type GeoDeadlineRejectReason string

const (
	// GeoDeadlineReasonOK marks a valid header.
	GeoDeadlineReasonOK GeoDeadlineRejectReason = ""
	// GeoDeadlineReasonMissingHeader means no deadline header was present.
	GeoDeadlineReasonMissingHeader GeoDeadlineRejectReason = "missing_deadline"
	// GeoDeadlineReasonMalformed means the header could not be parsed.
	GeoDeadlineReasonMalformed GeoDeadlineRejectReason = "malformed_deadline"
	// GeoDeadlineReasonUnknownVersion means the protocol version is unsupported.
	GeoDeadlineReasonUnknownVersion GeoDeadlineRejectReason = "unknown_version"
	// GeoDeadlineReasonUnknownKey means the key_id is not in the key ring.
	GeoDeadlineReasonUnknownKey GeoDeadlineRejectReason = "unknown_key"
	// GeoDeadlineReasonInvalidSignature means the HMAC did not verify.
	GeoDeadlineReasonInvalidSignature GeoDeadlineRejectReason = "invalid_signature"
	// GeoDeadlineReasonExpired means the signed deadline has already passed.
	GeoDeadlineReasonExpired GeoDeadlineRejectReason = "expired_deadline"
)

// GeoDeadlineKeyRing holds the keys accepted for signature verification
// (design §6.4). During rotation it contains the current key and at most one
// previous key; every secret is exactly 32 random bytes.
type GeoDeadlineKeyRing struct {
	ActiveKeyID string
	Keys        map[string][]byte
}

// loadGeoDeadlineKeyRing parses and validates the deadline key file (design
// §6.4). The top level may only contain active_key_id and keys; keys holds one
// or two entries and must contain the active key; key ids match
// [A-Za-z0-9._-]{1,32}; secrets are unpadded Base64URL decoding to exactly 32
// bytes. Duplicate keys, unknown fields, empty values, invalid encodings and
// more than two keys are all rejected. Error text never contains any input
// value, including secrets.
func loadGeoDeadlineKeyRing(path string) (*GeoDeadlineKeyRing, error) {
	// Design §7.2: the key file must be a regular file with no group or world
	// write permission; symbolic links and special files are rejected. The
	// deployment scheme is 0640 root:65532 on the host: Compose file secrets
	// are bind mounts that preserve host permissions (compose "mode" is
	// ignored for file secrets), so the non-root proxy (65532:65532) reads
	// via the group bit. Error text never contains the path.
	lst, err := os.Lstat(path)
	if err != nil {
		return nil, errors.New("deadline key file is not readable")
	}
	if lst.Mode()&os.ModeSymlink != 0 {
		return nil, errors.New("deadline key file must not be a symbolic link")
	}
	st, err := os.Stat(path)
	if err != nil {
		return nil, errors.New("deadline key file is not readable")
	}
	if !st.Mode().IsRegular() {
		return nil, errors.New("deadline key file must be a regular file")
	}
	if st.Mode().Perm()&0o022 != 0 {
		return nil, errors.New("deadline key file must not be group or world writable")
	}

	raw, err := ioutil.ReadFile(path)
	if err != nil || !utf8.Valid(raw) {
		return nil, errors.New("deadline key file is not readable")
	}

	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	value, err := parseGeoJSONValue(dec)
	if err != nil {
		if err == errGeoDuplicateJSONKey {
			return nil, errors.New("deadline key file contains duplicate JSON key(s)")
		}
		return nil, errors.New("deadline key file is not valid JSON")
	}
	// The document must be exactly one JSON value; anything trailing is invalid.
	if _, err := dec.Token(); err != io.EOF {
		return nil, errors.New("deadline key file is not valid JSON")
	}

	top, ok := value.(map[string]interface{})
	if !ok {
		return nil, errors.New("deadline key file top level must be a JSON object")
	}
	for field := range top {
		if field != "active_key_id" && field != "keys" {
			return nil, errors.New("deadline key file contains unknown top-level field(s)")
		}
	}

	activeKeyID, ok := top["active_key_id"].(string)
	if !ok || !geoKeyIDRegexp.MatchString(activeKeyID) {
		return nil, errors.New("active_key_id must be a string matching [A-Za-z0-9._-]{1,32}")
	}

	keysRaw, ok := top["keys"].(map[string]interface{})
	if !ok {
		return nil, errors.New("keys must be a non-null JSON object")
	}
	if len(keysRaw) == 0 {
		return nil, errors.New("keys must contain at least one key")
	}
	if len(keysRaw) > geoMaxKeys {
		return nil, fmt.Errorf("keys must contain at most %d keys", geoMaxKeys)
	}
	if _, ok := keysRaw[activeKeyID]; !ok {
		return nil, errors.New("keys must contain active_key_id")
	}

	keys := make(map[string][]byte, len(keysRaw))
	for keyID, secretValue := range keysRaw {
		if !geoKeyIDRegexp.MatchString(keyID) {
			return nil, errors.New("key_id must match [A-Za-z0-9._-]{1,32}")
		}
		secret, ok := secretValue.(string)
		if !ok {
			return nil, errors.New("secret must be a string")
		}
		decoded, err := decodeGeoSecret(secret)
		if err != nil {
			return nil, err
		}
		keys[keyID] = decoded
	}

	return &GeoDeadlineKeyRing{ActiveKeyID: activeKeyID, Keys: keys}, nil
}

// parseGeoJSONValue decodes one JSON value from the decoder while rejecting
// duplicate object keys at any nesting level.
func parseGeoJSONValue(dec *json.Decoder) (interface{}, error) {
	tok, err := dec.Token()
	if err != nil {
		return nil, err
	}
	delim, ok := tok.(json.Delim)
	if !ok {
		return tok, nil
	}
	switch delim {
	case '{':
		obj := map[string]interface{}{}
		for dec.More() {
			keyTok, err := dec.Token()
			if err != nil {
				return nil, err
			}
			key, ok := keyTok.(string)
			if !ok {
				return nil, errors.New("invalid JSON object key")
			}
			if _, dup := obj[key]; dup {
				return nil, errGeoDuplicateJSONKey
			}
			value, err := parseGeoJSONValue(dec)
			if err != nil {
				return nil, err
			}
			obj[key] = value
		}
		// Consume the closing '}'.
		if _, err := dec.Token(); err != nil {
			return nil, err
		}
		return obj, nil
	case '[':
		arr := []interface{}{}
		for dec.More() {
			value, err := parseGeoJSONValue(dec)
			if err != nil {
				return nil, err
			}
			arr = append(arr, value)
		}
		// Consume the closing ']'.
		if _, err := dec.Token(); err != nil {
			return nil, err
		}
		return arr, nil
	default:
		return nil, errors.New("unexpected JSON delimiter")
	}
}

// decodeGeoSecret enforces the unpadded Base64URL encoding with exactly 32
// decoded bytes, matching the Python reference implementation's rejection
// matrix (regexp check, then length mod 4, then decode, then byte length).
func decodeGeoSecret(value string) ([]byte, error) {
	if !geoBase64URLRegexp.MatchString(value) || len(value)%4 == 1 {
		return nil, errors.New("secret must be unpadded Base64URL")
	}
	decoded, err := base64.RawURLEncoding.DecodeString(value)
	if err != nil {
		return nil, errors.New("secret must be unpadded Base64URL")
	}
	if len(decoded) != geoSecretBytes {
		return nil, fmt.Errorf("secret must decode to exactly %d bytes", geoSecretBytes)
	}
	return decoded, nil
}

// validateGeoDeadlineHeader validates the X-GEO-Link-Check-Deadline header
// values (design §6.3). On success it returns the effective deadline, which is
// the earlier of the signed deadline and receivedAt+hardTimeout. It accepts no
// whitespace tolerance, extra fields, case variants or multiple header values,
// and verifies the HMAC in constant time via hmac.Equal. Errors never contain
// header content, keys or secrets.
func validateGeoDeadlineHeader(
	values []string,
	ring *GeoDeadlineKeyRing,
	receivedAt time.Time,
	hardTimeout time.Duration,
) (time.Time, GeoDeadlineRejectReason, error) {
	reject := func(reason GeoDeadlineRejectReason) (time.Time, GeoDeadlineRejectReason, error) {
		return time.Time{}, reason, fmt.Errorf("geo deadline rejected: %s", reason)
	}

	// A non-positive hard timeout is a configuration error; reject it even if
	// the caller bypassed the Validate() gate instead of silently returning an
	// already-expired budget.
	if hardTimeout <= 0 {
		return time.Time{}, GeoDeadlineReasonMalformed, errors.New("geo deadline rejected: invalid hard_timeout")
	}
	if ring == nil || len(ring.Keys) == 0 {
		return reject(GeoDeadlineReasonInvalidSignature)
	}
	if len(values) == 0 {
		return reject(GeoDeadlineReasonMissingHeader)
	}
	if len(values) > 1 {
		return reject(GeoDeadlineReasonMalformed)
	}

	fields := strings.Split(values[0], ";")
	if len(fields) != geoDeadlineHeaderFields {
		return reject(GeoDeadlineReasonMalformed)
	}
	if fields[0] != GeoDeadlineProtocolVersion {
		return reject(GeoDeadlineReasonUnknownVersion)
	}
	keyID := fields[1]
	if !geoKeyIDRegexp.MatchString(keyID) {
		return reject(GeoDeadlineReasonUnknownKey)
	}
	secret, ok := ring.Keys[keyID]
	if !ok {
		return reject(GeoDeadlineReasonUnknownKey)
	}
	checkID := fields[2]
	if !geoCheckIDRegexp.MatchString(checkID) {
		return reject(GeoDeadlineReasonMalformed)
	}
	deadlineMs, err := strconv.ParseInt(fields[3], 10, 64)
	if err != nil || deadlineMs < 0 {
		return reject(GeoDeadlineReasonMalformed)
	}
	expectedSig, err := hex.DecodeString(fields[4])
	if err != nil || !geoSigHexRegexp.MatchString(fields[4]) {
		return reject(GeoDeadlineReasonMalformed)
	}

	// Rebuild the payload from the exact header fields (no normalization), so
	// any canonical-form deviation breaks the signature.
	payload := strings.Join([]string{GeoDeadlineProtocolVersion, keyID, checkID, fields[3]}, "\n")
	mac := hmac.New(sha256.New, secret)
	mac.Write([]byte(payload))
	if !hmac.Equal(expectedSig, mac.Sum(nil)) {
		return reject(GeoDeadlineReasonInvalidSignature)
	}

	signedDeadline := time.UnixMilli(deadlineMs)
	if !signedDeadline.After(receivedAt) {
		return reject(GeoDeadlineReasonExpired)
	}
	effectiveDeadline := signedDeadline
	if cap := receivedAt.Add(hardTimeout); effectiveDeadline.After(cap) {
		effectiveDeadline = cap
	}
	return effectiveDeadline, GeoDeadlineReasonOK, nil
}

// validateGeoProductionGates enforces the controlled-proxy production
// configuration (design §7.2 / §9): all six new fields valid, hard_timeout in
// (0, 8s], ports exactly {80, 443}, private ranges off, no explicit allow
// rules, no upstream proxy / selector / MITM, health endpoint on loopback
// only, and a valid deadline key file. It also fixes the default clock and
// loads the key ring. Errors never contain key material.
func (config *Config) validateGeoProductionGates() error {
	if !config.RequireGeoDeadlineHeader {
		return errors.New("require_geo_deadline_header must be true")
	}
	if config.DeadlineKeysFile == "" {
		return errors.New("deadline_keys_file must be set")
	}
	if config.HardTimeout <= 0 {
		return errors.New("hard_timeout must be greater than 0")
	}
	if config.HardTimeout > GeoDeadlineHardTimeout {
		return errors.New("hard_timeout must not exceed 8s")
	}
	if !config.DisableKeepAlives {
		return errors.New("disable_keepalives must be true")
	}
	if !isAllowedDestinationPorts(config.AllowedDestinationPorts) {
		return errors.New("allowed_destination_ports must be exactly {80, 443}")
	}
	if config.UnsafeAllowPrivateRanges {
		return errors.New("unsafe_allow_private_ranges must be false")
	}
	// Both allow_ranges and allow_addresses feed into AllowRanges (RuleRange),
	// so a single non-empty check covers the "no explicit allow rules" gate.
	if len(config.AllowRanges) > 0 {
		return errors.New("allow_ranges and allow_addresses must be empty")
	}
	if config.UpstreamHttpProxyAddr != "" {
		return errors.New("upstream HTTP proxy must not be configured")
	}
	if config.UpstreamHttpsProxyAddr != "" {
		return errors.New("upstream HTTPS proxy must not be configured")
	}
	if config.UpstreamProxySelector != nil {
		return errors.New("upstream proxy selector must not be configured")
	}
	if config.MitmTLSConfig != nil {
		return errors.New("mitm must not be enabled")
	}
	if !isLoopbackListenAddress(config.HealthListenAddress) {
		return errors.New("health_listen_address must bind to loopback only")
	}

	if config.Now == nil {
		config.Now = time.Now
	}
	ring, err := loadGeoDeadlineKeyRing(config.DeadlineKeysFile)
	if err != nil {
		return err
	}
	config.DeadlineKeys = ring
	return nil
}

// isAllowedDestinationPorts reports whether the port set is exactly {80, 443}
// (design §9).
func isAllowedDestinationPorts(ports map[uint16]struct{}) bool {
	if len(ports) != 2 {
		return false
	}
	_, ok80 := ports[80]
	_, ok443 := ports[443]
	return ok80 && ok443
}

// isLoopbackListenAddress reports whether addr is host:port with a loopback
// IP host and a numeric port (design §7.2: the health endpoint binds to the
// container loopback address only; a non-numeric port cannot be bound and
// must fail configuration, not the listener).
func isLoopbackListenAddress(addr string) bool {
	host, portStr, err := net.SplitHostPort(addr)
	if err != nil {
		return false
	}
	if _, err := strconv.ParseUint(portStr, 10, 16); err != nil {
		return false
	}
	ip := net.ParseIP(host)
	return ip != nil && ip.IsLoopback()
}
