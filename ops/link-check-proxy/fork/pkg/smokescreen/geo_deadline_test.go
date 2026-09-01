//go:build !nounit
// +build !nounit

package smokescreen

import (
	"crypto/hmac"
	"crypto/sha256"
	"crypto/tls"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io/ioutil"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
	"github.com/stripe/goproxy"
)

// Public deterministic protocol vectors locked in
// ops/link-check-proxy/testdata/deadline_vectors.json (shared with the Python
// reference implementation in backend/app/geo_monitoring/services/work_link_proxy_deadline.py).
// These constants mirror the Python test file and are used only to build local
// key files and headers; the shared vector file itself is read by
// TestGeoDeadlineSharedVectorLocksProtocol.
const (
	testKeyID               = "test-key-1"
	testSecretBase64URL     = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
	testCheckID             = "00112233445566778899aabbccddeeff"
	testPrevKeyID           = "prev-key"
	testPrevSecretBase64URL = "AgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4fICE"
)

// ---------- helpers ----------

func testSecret(t *testing.T) []byte {
	t.Helper()
	secret, err := base64.RawURLEncoding.DecodeString(testSecretBase64URL)
	require.NoError(t, err)
	require.Len(t, secret, 32)
	return secret
}

func testPrevSecret(t *testing.T) []byte {
	t.Helper()
	secret, err := base64.RawURLEncoding.DecodeString(testPrevSecretBase64URL)
	require.NoError(t, err)
	require.Len(t, secret, 32)
	return secret
}

func signDeadlineHeader(t *testing.T, keyID string, secret []byte, checkID string, deadlineMs int64) string {
	t.Helper()
	payload := strings.Join(
		[]string{"v1", keyID, checkID, strconv.FormatInt(deadlineMs, 10)},
		"\n",
	)
	mac := hmac.New(sha256.New, secret)
	mac.Write([]byte(payload))
	return strings.Join(
		[]string{
			"v1",
			keyID,
			checkID,
			strconv.FormatInt(deadlineMs, 10),
			hex.EncodeToString(mac.Sum(nil)),
		},
		";",
	)
}

func testRing(activeKeyID string, keys map[string][]byte) *GeoDeadlineKeyRing {
	return &GeoDeadlineKeyRing{ActiveKeyID: activeKeyID, Keys: keys}
}

func writeDeadlineKeysFile(t *testing.T, content string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "deadline_keys.json")
	require.NoError(t, ioutil.WriteFile(path, []byte(content), 0600))
	return path
}

func writeValidDeadlineKeysFile(t *testing.T) string {
	t.Helper()
	return writeDeadlineKeysFile(
		t,
		fmt.Sprintf(
			`{"active_key_id": %q, "keys": {%q: %q}}`,
			testKeyID, testKeyID, testSecretBase64URL,
		),
	)
}

func loadSharedDeadlineVector(t *testing.T) map[string]interface{} {
	t.Helper()
	var path string
	for _, candidate := range []string{
		os.Getenv("DEADLINE_VECTORS"),
		// cwd is the package dir: <repo>/ops/link-check-proxy/fork/pkg/smokescreen.
		// Up three levels reaches ops/link-check-proxy; in the fixed Go builder
		// container the same relative path reaches the /testdata mount.
		filepath.Join("..", "..", "..", "testdata", "deadline_vectors.json"),
		filepath.Join("/", "testdata", "deadline_vectors.json"),
	} {
		if candidate == "" {
			continue
		}
		if _, err := os.Stat(candidate); err == nil {
			path = candidate
			break
		}
	}
	require.NotEmpty(t, path, "deadline_vectors.json not found (mount ops/link-check-proxy/testdata at /testdata)")
	raw, err := ioutil.ReadFile(path)
	require.NoError(t, err)
	var vector map[string]interface{}
	require.NoError(t, json.Unmarshal(raw, &vector))
	return vector
}

func newValidGeoProductionConfig(t *testing.T) *Config {
	t.Helper()
	cfg := NewConfig()
	cfg.RequireGeoDeadlineHeader = true
	cfg.DeadlineKeysFile = writeValidDeadlineKeysFile(t)
	cfg.HardTimeout = GeoDeadlineHardTimeout
	cfg.DisableKeepAlives = true
	cfg.AllowedDestinationPorts = map[uint16]struct{}{80: {}, 443: {}}
	cfg.HealthListenAddress = "127.0.0.1:4751"
	return cfg
}

// ---------- shared vector & protocol ----------

func TestGeoDeadlineSharedVectorLocksProtocol(t *testing.T) {
	vector := loadSharedDeadlineVector(t)
	keyID := vector["key_id"].(string)
	secretB64 := vector["secret_base64url"].(string)
	checkID := vector["check_id"].(string)
	deadlineMs := int64(vector["deadline_epoch_ms"].(float64))
	payload := vector["payload"].(string)
	signatureHex := vector["signature_hex"].(string)

	secret, err := base64.RawURLEncoding.DecodeString(secretB64)
	require.NoError(t, err)
	require.Len(t, secret, 32)

	// The vector payload/signature must reproduce with an independent HMAC
	// computation over the protocol fields, locking the cross-language protocol.
	mac := hmac.New(sha256.New, secret)
	mac.Write([]byte(payload))
	require.Equal(t, signatureHex, hex.EncodeToString(mac.Sum(nil)))

	// A header assembled from the vector must validate against the ring.
	header := strings.Join(
		[]string{"v1", keyID, checkID, strconv.FormatInt(deadlineMs, 10), signatureHex},
		";",
	)
	ring := testRing(keyID, map[string][]byte{keyID: secret})
	receivedAt := time.UnixMilli(deadlineMs - 2000)
	effective, reason, err := validateGeoDeadlineHeader(
		[]string{header}, ring, receivedAt, GeoDeadlineHardTimeout,
	)
	require.NoError(t, err)
	require.Equal(t, GeoDeadlineReasonOK, reason)
	require.Equal(t, time.UnixMilli(deadlineMs), effective)
}

func TestGeoDeadlineHeaderValid(t *testing.T) {
	secret := testSecret(t)
	ring := testRing(testKeyID, map[string][]byte{testKeyID: secret})
	receivedAt := time.UnixMilli(1_000_000_000)
	header := signDeadlineHeader(t, testKeyID, secret, testCheckID, 1_000_000_000+4000)

	effective, reason, err := validateGeoDeadlineHeader(
		[]string{header}, ring, receivedAt, GeoDeadlineHardTimeout,
	)
	require.NoError(t, err)
	require.Equal(t, GeoDeadlineReasonOK, reason)
	// Signed deadline is earlier than receivedAt+8s, so it is used as-is.
	require.Equal(t, time.UnixMilli(1_000_000_000+4000), effective)
}

func TestGeoDeadlineHeaderValidWithAnyRingKey(t *testing.T) {
	// During rotation the proxy holds new+old keys; headers signed with either
	// must validate (design §6.4).
	ring := testRing(testKeyID, map[string][]byte{
		testKeyID:     testSecret(t),
		testPrevKeyID: testPrevSecret(t),
	})
	receivedAt := time.UnixMilli(1_000_000_000)
	header := signDeadlineHeader(t, testPrevKeyID, testPrevSecret(t), testCheckID, 1_000_000_000+4000)

	effective, reason, err := validateGeoDeadlineHeader(
		[]string{header}, ring, receivedAt, GeoDeadlineHardTimeout,
	)
	require.NoError(t, err)
	require.Equal(t, GeoDeadlineReasonOK, reason)
	require.Equal(t, time.UnixMilli(1_000_000_000+4000), effective)
}

func TestGeoDeadlineHeaderFutureBeyondHardTimeoutIsTruncated(t *testing.T) {
	secret := testSecret(t)
	ring := testRing(testKeyID, map[string][]byte{testKeyID: secret})
	receivedAt := time.UnixMilli(1_000_000_000)
	// Signed deadline 30s in the future: accepted, but the effective deadline
	// must be capped at receivedAt + hardTimeout (8s).
	header := signDeadlineHeader(t, testKeyID, secret, testCheckID, 1_000_000_000+30_000)

	effective, reason, err := validateGeoDeadlineHeader(
		[]string{header}, ring, receivedAt, GeoDeadlineHardTimeout,
	)
	require.NoError(t, err)
	require.Equal(t, GeoDeadlineReasonOK, reason)
	require.Equal(t, receivedAt.Add(GeoDeadlineHardTimeout), effective)
	require.Equal(t, time.UnixMilli(1_000_000_000+8_000), effective)
}

func TestGeoDeadlineHeaderRejectsNonPositiveHardTimeout(t *testing.T) {
	secret := testSecret(t)
	ring := testRing(testKeyID, map[string][]byte{testKeyID: secret})
	receivedAt := time.UnixMilli(1_000_000_000)
	header := signDeadlineHeader(t, testKeyID, secret, testCheckID, 1_000_000_000+4000)

	// A non-positive hard timeout is a configuration error and must be
	// rejected even if the caller bypasses the Validate() gate.
	for _, bad := range []time.Duration{0, -time.Second} {
		effective, reason, err := validateGeoDeadlineHeader(
			[]string{header}, ring, receivedAt, bad,
		)
		require.Error(t, err, "hardTimeout %v", bad)
		require.Contains(t, err.Error(), "hard_timeout", "hardTimeout %v", bad)
		require.Equal(t, GeoDeadlineReasonMalformed, reason, "hardTimeout %v", bad)
		require.True(t, effective.IsZero(), "hardTimeout %v", bad)
	}
}

func TestGeoDeadlineHeaderExpired(t *testing.T) {
	secret := testSecret(t)
	ring := testRing(testKeyID, map[string][]byte{testKeyID: secret})
	receivedAt := time.UnixMilli(1_000_000_000)

	// Signed deadline in the past.
	header := signDeadlineHeader(t, testKeyID, secret, testCheckID, 1_000_000_000-1000)
	effective, reason, err := validateGeoDeadlineHeader(
		[]string{header}, ring, receivedAt, GeoDeadlineHardTimeout,
	)
	require.Equal(t, GeoDeadlineReasonExpired, reason)
	require.Error(t, err)
	require.True(t, effective.IsZero())

	// Signed deadline exactly equal to the receive time is also expired.
	header = signDeadlineHeader(t, testKeyID, secret, testCheckID, 1_000_000_000)
	_, reason, err = validateGeoDeadlineHeader(
		[]string{header}, ring, receivedAt, GeoDeadlineHardTimeout,
	)
	require.Equal(t, GeoDeadlineReasonExpired, reason)
	require.Error(t, err)
}

func TestGeoDeadlineHeaderMissing(t *testing.T) {
	secret := testSecret(t)
	ring := testRing(testKeyID, map[string][]byte{testKeyID: secret})
	receivedAt := time.UnixMilli(1_000_000_000)

	_, reason, err := validateGeoDeadlineHeader(nil, ring, receivedAt, GeoDeadlineHardTimeout)
	require.Equal(t, GeoDeadlineReasonMissingHeader, reason)
	require.Error(t, err)
	require.Contains(t, err.Error(), "missing_deadline")
}

func TestGeoDeadlineHeaderMultipleValuesRejected(t *testing.T) {
	secret := testSecret(t)
	ring := testRing(testKeyID, map[string][]byte{testKeyID: secret})
	receivedAt := time.UnixMilli(1_000_000_000)
	header := signDeadlineHeader(t, testKeyID, secret, testCheckID, 1_000_000_000+4000)

	_, reason, err := validateGeoDeadlineHeader(
		[]string{header, header}, ring, receivedAt, GeoDeadlineHardTimeout,
	)
	require.Equal(t, GeoDeadlineReasonMalformed, reason)
	require.Error(t, err)
}

func TestGeoDeadlineHeaderUnknownVersion(t *testing.T) {
	secret := testSecret(t)
	ring := testRing(testKeyID, map[string][]byte{testKeyID: secret})
	receivedAt := time.UnixMilli(1_000_000_000)
	header := signDeadlineHeader(t, testKeyID, secret, testCheckID, 1_000_000_000+4000)

	for _, version := range []string{"v2", "V1", "v1 ", " v1"} {
		_, reason, err := validateGeoDeadlineHeader(
			[]string{strings.Replace(header, "v1;", version+";", 1)},
			ring, receivedAt, GeoDeadlineHardTimeout,
		)
		require.Equal(t, GeoDeadlineReasonUnknownVersion, reason, "version %q", version)
		require.Error(t, err)
	}
}

func TestGeoDeadlineHeaderUnknownKey(t *testing.T) {
	secret := testSecret(t)
	ring := testRing(testKeyID, map[string][]byte{testKeyID: secret})
	receivedAt := time.UnixMilli(1_000_000_000)
	header := signDeadlineHeader(t, testKeyID, secret, testCheckID, 1_000_000_000+4000)

	// A key_id that is not in the ring.
	unknown := strings.Replace(header, testKeyID, "not-in-ring", 1)
	_, reason, err := validateGeoDeadlineHeader(
		[]string{unknown}, ring, receivedAt, GeoDeadlineHardTimeout,
	)
	require.Equal(t, GeoDeadlineReasonUnknownKey, reason)
	require.Error(t, err)

	// A key_id that violates the key_id format can never be in the ring.
	badFormat := strings.Replace(header, testKeyID, "bad key!", 1)
	_, reason, err = validateGeoDeadlineHeader(
		[]string{badFormat}, ring, receivedAt, GeoDeadlineHardTimeout,
	)
	require.Equal(t, GeoDeadlineReasonUnknownKey, reason)
	require.Error(t, err)
}

func TestGeoDeadlineHeaderMalformed(t *testing.T) {
	secret := testSecret(t)
	ring := testRing(testKeyID, map[string][]byte{testKeyID: secret})
	receivedAt := time.UnixMilli(1_000_000_000)
	base := signDeadlineHeader(t, testKeyID, secret, testCheckID, 1_000_000_000+4000)

	fields := strings.Split(base, ";")
	malformed := map[string]string{
		"too few fields":       strings.Join(fields[:4], ";"),
		"too many fields":      base + ";extra",
		"empty value":          "",
		"bad check id":         "v1;" + testKeyID + ";NOT-32-HEX;" + fields[3] + ";" + fields[4],
		"check id uppercase":   "v1;" + testKeyID + ";00112233445566778899AABBCCDDEEFF;" + fields[3] + ";" + fields[4],
		"bad deadline":         "v1;" + testKeyID + ";" + testCheckID + ";not-a-number;" + fields[4],
		"negative deadline":    "v1;" + testKeyID + ";" + testCheckID + ";-1000;" + fields[4],
		"deadline overflow":    "v1;" + testKeyID + ";" + testCheckID + ";99999999999999999999999;" + fields[4],
		"bad signature format": "v1;" + testKeyID + ";" + testCheckID + ";" + fields[3] + ";abc",
		"signature uppercase":  "v1;" + testKeyID + ";" + testCheckID + ";" + fields[3] + ";05238ED4EBED94A54D55A3A54289249DD9DCA26A158C720E75B46BF9880A37F0",
		"whitespace tolerated": base + " ",
	}
	for name, header := range malformed {
		_, reason, err := validateGeoDeadlineHeader(
			[]string{header}, ring, receivedAt, GeoDeadlineHardTimeout,
		)
		require.Equal(t, GeoDeadlineReasonMalformed, reason, "case %q header %q", name, header)
		require.Error(t, err, "case %q", name)
	}
}

func TestGeoDeadlineHeaderInvalidSignature(t *testing.T) {
	secret := testSecret(t)
	ring := testRing(testKeyID, map[string][]byte{testKeyID: secret})
	receivedAt := time.UnixMilli(1_000_000_000)
	base := signDeadlineHeader(t, testKeyID, secret, testCheckID, 1_000_000_000+4000)

	// Same-length garbage and single-character tampering must both take the
	// constant-time hmac.Equal path and be rejected.
	sig := strings.Split(base, ";")[4]
	require.Len(t, sig, 64)

	flip := func(s string, i int) string {
		c := s[i]
		if c == '0' {
			c = '1'
		} else {
			c = '0'
		}
		return s[:i] + string(c) + s[i+1:]
	}

	tampered := map[string]string{
		"all zeros":      strings.Repeat("0", 64),
		"one char flip":  flip(sig, 0),
		"last char flip": flip(sig, 63),
		"reordered":      reverseString(sig),
	}
	for name, badSig := range tampered {
		header := "v1;" + testKeyID + ";" + testCheckID + ";1000004000;" + badSig
		_, reason, err := validateGeoDeadlineHeader(
			[]string{header}, ring, receivedAt, GeoDeadlineHardTimeout,
		)
		require.Equal(t, GeoDeadlineReasonInvalidSignature, reason, "case %q", name)
		require.Error(t, err, "case %q", name)
	}

	// A signature computed with the old key must not validate against the new key.
	stale := signDeadlineHeader(t, testKeyID, testPrevSecret(t), testCheckID, 1_000_000_000+4000)
	_, reason, err := validateGeoDeadlineHeader(
		[]string{stale}, ring, receivedAt, GeoDeadlineHardTimeout,
	)
	require.Equal(t, GeoDeadlineReasonInvalidSignature, reason)
	require.Error(t, err)
}

func reverseString(s string) string {
	b := []byte(s)
	for i, j := 0, len(b)-1; i < j; i, j = i+1, j-1 {
		b[i], b[j] = b[j], b[i]
	}
	return string(b)
}

// ---------- key file rejection matrix (design §6.4, parity with Python) ----------

func TestGeoDeadlineKeyRingAcceptsSingleAndTwoKeys(t *testing.T) {
	ring, err := loadGeoDeadlineKeyRing(writeValidDeadlineKeysFile(t))
	require.NoError(t, err)
	require.Equal(t, testKeyID, ring.ActiveKeyID)
	require.Equal(t, map[string][]byte{testKeyID: testSecret(t)}, ring.Keys)
	require.Len(t, ring.Keys[testKeyID], 32)

	path := writeDeadlineKeysFile(
		t,
		fmt.Sprintf(
			`{"active_key_id": %q, "keys": {%q: %q, %q: %q}}`,
			testKeyID, testKeyID, testSecretBase64URL, testPrevKeyID, testPrevSecretBase64URL,
		),
	)
	ring, err = loadGeoDeadlineKeyRing(path)
	require.NoError(t, err)
	require.Equal(t, testKeyID, ring.ActiveKeyID)
	require.Len(t, ring.Keys, 2)
	require.Equal(t, testPrevSecret(t), ring.Keys[testPrevKeyID])
}

func TestGeoDeadlineKeyRingActiveKeyIDRequiredAndPresent(t *testing.T) {
	cases := map[string]string{
		"missing active_key_id": fmt.Sprintf(`{"keys": {%q: %q}}`, testKeyID, testSecretBase64URL),
		"active not in keys": fmt.Sprintf(
			`{"active_key_id": "ghost", "keys": {%q: %q}}`, testKeyID, testSecretBase64URL,
		),
	}
	for name, content := range cases {
		_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, content))
		require.Error(t, err, "case %q", name)
		require.Contains(t, err.Error(), "active_key_id", "case %q", name)
	}
}

func TestGeoDeadlineKeyRingRejectsInvalidActiveKeyID(t *testing.T) {
	for _, bad := range []string{"bad key!", "中文key", "a/b", "", strings.Repeat("a", 33)} {
		_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, fmt.Sprintf(
			`{"active_key_id": %q, "keys": {%q: %q}}`, bad, bad, testSecretBase64URL,
		)))
		require.Error(t, err, "active_key_id %q", bad)
		require.Contains(t, err.Error(), "[A-Za-z0-9._-]{1,32}", "active_key_id %q", bad)
		if bad != "" {
			require.NotContains(t, err.Error(), bad, "active_key_id %q", bad)
		}
	}
}

func TestGeoDeadlineKeyRingRequiresKeysObject(t *testing.T) {
	cases := map[string]string{
		"keys missing":    fmt.Sprintf(`{"active_key_id": %q}`, testKeyID),
		"keys null":       fmt.Sprintf(`{"active_key_id": %q, "keys": null}`, testKeyID),
		"keys empty":      fmt.Sprintf(`{"active_key_id": %q, "keys": {}}`, testKeyID),
		"keys not object": fmt.Sprintf(`{"active_key_id": %q, "keys": "not-an-object"}`, testKeyID),
	}
	for name, content := range cases {
		_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, content))
		require.Error(t, err, "case %q", name)
		require.Contains(t, err.Error(), "keys", "case %q", name)
	}
}

func TestGeoDeadlineKeyRingRejectsMoreThanTwoKeys(t *testing.T) {
	content := fmt.Sprintf(
		`{"active_key_id": %q, "keys": {%q: %q, "prev-1": %q, "prev-2": %q}}`,
		testKeyID, testKeyID, testSecretBase64URL, testPrevSecretBase64URL, testPrevSecretBase64URL,
	)
	_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, content))
	require.Error(t, err)
	require.Contains(t, err.Error(), "at most 2")
}

func TestGeoDeadlineKeyRingRejectsUnknownTopLevelField(t *testing.T) {
	content := fmt.Sprintf(
		`{"active_key_id": %q, "keys": {%q: %q}, "extra": 1}`,
		testKeyID, testKeyID, testSecretBase64URL,
	)
	_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, content))
	require.Error(t, err)
	require.Contains(t, err.Error(), "unknown top-level")
}

func TestGeoDeadlineKeyRingRejectsDuplicateKeys(t *testing.T) {
	dupTop := fmt.Sprintf(
		`{"active_key_id": %q, "active_key_id": %q, "keys": {%q: %q}}`,
		testKeyID, testKeyID, testKeyID, testSecretBase64URL,
	)
	_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, dupTop))
	require.Error(t, err)
	require.Contains(t, err.Error(), "duplicate")

	dupInner := fmt.Sprintf(
		`{"active_key_id": %q, "keys": {%q: %q, %q: %q}}`,
		testKeyID, testKeyID, testSecretBase64URL, testKeyID, testSecretBase64URL,
	)
	_, err = loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, dupInner))
	require.Error(t, err)
	require.Contains(t, err.Error(), "duplicate")
}

func TestGeoDeadlineKeyRingRejectsInvalidKeyID(t *testing.T) {
	for _, bad := range []string{"bad key!", "中文key", "a/b", "", strings.Repeat("a", 33)} {
		// The active key stays valid and present so the per-key validation is
		// actually reached for the bad key_id.
		content := fmt.Sprintf(
			`{"active_key_id": %q, "keys": {%q: %q, %q: %q}}`,
			testKeyID, testKeyID, testSecretBase64URL, bad, testSecretBase64URL,
		)
		_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, content))
		require.Error(t, err, "key_id %q", bad)
		require.Contains(t, err.Error(), "[A-Za-z0-9._-]{1,32}", "key_id %q", bad)
		if bad != "" {
			require.NotContains(t, err.Error(), bad, "key_id %q", bad)
		}
	}
}

func TestGeoDeadlineKeyRingRejectsInvalidSecretEncoding(t *testing.T) {
	for _, bad := range []string{
		testSecretBase64URL + "=", // padded
		"!!not-base64!!",
		strings.Repeat("A", 45),
		"AA==", // padded short
		"",     // empty
	} {
		content := fmt.Sprintf(
			`{"active_key_id": %q, "keys": {%q: %q}}`, testKeyID, testKeyID, bad,
		)
		_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, content))
		require.Error(t, err, "secret %q", bad)
		require.Contains(t, err.Error(), "unpadded Base64URL", "secret %q", bad)
		if bad != "" {
			require.NotContains(t, err.Error(), bad, "secret %q", bad)
		}
	}
}

func TestGeoDeadlineKeyRingRejectsWrongSecretLength(t *testing.T) {
	for _, bad := range []string{"AAECAwQFBgcICQoLDA0ODw", "AAEC"} {
		content := fmt.Sprintf(
			`{"active_key_id": %q, "keys": {%q: %q}}`, testKeyID, testKeyID, bad,
		)
		_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, content))
		require.Error(t, err, "secret %q", bad)
		require.Contains(t, err.Error(), "exactly 32 bytes", "secret %q", bad)
		require.NotContains(t, err.Error(), bad, "secret %q", bad)
	}
}

func TestGeoDeadlineKeyRingRejectsNonStringSecret(t *testing.T) {
	for _, bad := range []string{"null", "123", "true", `["AAEC"]`} {
		content := fmt.Sprintf(
			`{"active_key_id": %q, "keys": {%q: %s}}`, testKeyID, testKeyID, bad,
		)
		_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, content))
		require.Error(t, err, "secret %q", bad)
		require.Contains(t, err.Error(), "secret must be a string", "secret %q", bad)
	}
}

func TestGeoDeadlineKeyRingRejectsUnreadableFile(t *testing.T) {
	_, err := loadGeoDeadlineKeyRing(filepath.Join(t.TempDir(), "no-such-file.json"))
	require.Error(t, err)
	require.Contains(t, err.Error(), "not readable")
}

func TestGeoDeadlineKeyRingAcceptsReadOnlyPermissions(t *testing.T) {
	path := writeValidDeadlineKeysFile(t)
	require.NoError(t, os.Chmod(path, 0o444))
	_, err := loadGeoDeadlineKeyRing(path)
	require.NoError(t, err)
}

func TestGeoDeadlineKeyRingRejectsGroupOrWorldWritable(t *testing.T) {
	for _, mode := range []os.FileMode{0o666, 0o664, 0o620} {
		path := writeValidDeadlineKeysFile(t)
		require.NoError(t, os.Chmod(path, mode))
		_, err := loadGeoDeadlineKeyRing(path)
		require.Error(t, err, "mode %o", mode)
		require.Contains(t, err.Error(), "writable", "mode %o", mode)
		require.NotContains(t, err.Error(), path, "mode %o", mode)
	}
}

func TestGeoDeadlineKeyRingRejectsSymlink(t *testing.T) {
	target := writeValidDeadlineKeysFile(t)
	linkPath := filepath.Join(t.TempDir(), "deadline_keys_link.json")
	require.NoError(t, os.Symlink(target, linkPath))

	_, err := loadGeoDeadlineKeyRing(linkPath)
	require.Error(t, err)
	require.Contains(t, err.Error(), "symbolic link")
	// Errors never echo the path.
	require.NotContains(t, err.Error(), linkPath)
	require.NotContains(t, err.Error(), target)
}

func TestGeoDeadlineKeyRingRejectsNonRegularFile(t *testing.T) {
	// A directory is not a regular key file.
	_, err := loadGeoDeadlineKeyRing(t.TempDir())
	require.Error(t, err)
	require.Contains(t, err.Error(), "regular file")
}

func TestGeoDeadlineKeyRingRejectsMalformedJSON(t *testing.T) {
	_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, "{not-json"))
	require.Error(t, err)
	require.Contains(t, err.Error(), "not valid JSON")

	// Trailing garbage after the top-level object is malformed too.
	_, err = loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, fmt.Sprintf(
		`{"active_key_id": %q, "keys": {%q: %q}} trailing`, testKeyID, testKeyID, testSecretBase64URL,
	)))
	require.Error(t, err)
	require.Contains(t, err.Error(), "not valid JSON")
}

func TestGeoDeadlineKeyRingRejectsNonObjectTopLevel(t *testing.T) {
	for _, raw := range []string{`"just-a-string"`, "[1, 2]", "null", "123"} {
		_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, raw))
		require.Error(t, err, "top %q", raw)
		require.Contains(t, err.Error(), "JSON object", "top %q", raw)
	}
}

func TestGeoDeadlineKeyRingErrorsNeverEchoSecret(t *testing.T) {
	cases := []string{
		fmt.Sprintf(
			`{"active_key_id": %q, "keys": {%q: %q}}`, testKeyID, testKeyID, testSecretBase64URL+"=",
		),
		fmt.Sprintf(
			`{"active_key_id": %q, "keys": {%q: %q}}`, testKeyID, testKeyID, "AAECAwQFBgcICQoLDA0ODw",
		),
		fmt.Sprintf(`{"active_key_id": %q, "keys": {%q: null}}`, testKeyID, testKeyID),
		fmt.Sprintf(`{"active_key_id": %q, "unknown": 1, "keys": {%q: %q}}`, testKeyID, testKeyID, testSecretBase64URL),
		fmt.Sprintf(`{"active_key_id": "ghost", "keys": {%q: %q}}`, testKeyID, testSecretBase64URL),
		fmt.Sprintf(`{"active_key_id": %q, "keys": {}}`, testKeyID),
		"{" + testSecretBase64URL,
	}
	for i, content := range cases {
		_, err := loadGeoDeadlineKeyRing(writeDeadlineKeysFile(t, content))
		require.Error(t, err, "case %d", i)
		require.NotContains(t, err.Error(), testSecretBase64URL, "case %d", i)
	}
}

// ---------- production config gates (design §7.2 / §9) ----------

func TestGeoProductionConfigValid(t *testing.T) {
	cfg := newValidGeoProductionConfig(t)
	require.NoError(t, cfg.Validate())
	require.NotNil(t, cfg.DeadlineKeys)
	require.Equal(t, testKeyID, cfg.DeadlineKeys.ActiveKeyID)
	// Default clock is fixed to time.Now by Validate.
	require.NotNil(t, cfg.Now)
	before := time.Now().Add(-time.Minute)
	now := cfg.Now()
	after := time.Now().Add(time.Minute)
	require.True(t, now.After(before) && now.Before(after))
}

func TestGeoProductionConfigClockInjection(t *testing.T) {
	cfg := newValidGeoProductionConfig(t)
	fixed := func() time.Time { return time.UnixMilli(123_456_789) }
	cfg.Now = fixed
	require.NoError(t, cfg.Validate())
	// Validate must keep an injected clock instead of replacing it with time.Now.
	require.NotNil(t, cfg.Now)
	require.Equal(t, time.UnixMilli(123_456_789), cfg.Now())
}

func TestGeoProductionConfigGates(t *testing.T) {
	cases := []struct {
		name        string
		errContains string
		mutate      func(cfg *Config)
	}{
		{
			name:        "require header false",
			errContains: "require_geo_deadline_header",
			mutate:      func(cfg *Config) { cfg.RequireGeoDeadlineHeader = false },
		},
		{
			name:        "deadline keys file empty",
			errContains: "deadline_keys_file",
			mutate:      func(cfg *Config) { cfg.DeadlineKeysFile = "" },
		},
		{
			name:        "hard timeout zero",
			errContains: "hard_timeout",
			mutate:      func(cfg *Config) { cfg.HardTimeout = 0 },
		},
		{
			name:        "hard timeout negative",
			errContains: "hard_timeout",
			mutate:      func(cfg *Config) { cfg.HardTimeout = -time.Second },
		},
		{
			name:        "hard timeout over 8s",
			errContains: "hard_timeout",
			mutate:      func(cfg *Config) { cfg.HardTimeout = 9 * time.Second },
		},
		{
			name:        "disable keepalives false",
			errContains: "disable_keepalives",
			mutate:      func(cfg *Config) { cfg.DisableKeepAlives = false },
		},
		{
			name:        "ports empty",
			errContains: "allowed_destination_ports",
			mutate:      func(cfg *Config) { cfg.AllowedDestinationPorts = map[uint16]struct{}{} },
		},
		{
			name:        "ports only 80",
			errContains: "allowed_destination_ports",
			mutate:      func(cfg *Config) { cfg.AllowedDestinationPorts = map[uint16]struct{}{80: {}} },
		},
		{
			name:        "ports extra",
			errContains: "allowed_destination_ports",
			mutate:      func(cfg *Config) { cfg.AllowedDestinationPorts = map[uint16]struct{}{80: {}, 443: {}, 8080: {}} },
		},
		{
			name:        "private ranges on",
			errContains: "unsafe_allow_private_ranges",
			mutate:      func(cfg *Config) { cfg.UnsafeAllowPrivateRanges = true },
		},
		{
			name:        "allow ranges non-empty",
			errContains: "allow_ranges",
			mutate: func(cfg *Config) {
				require.NoError(t, cfg.SetAllowRanges([]string{"10.0.0.0/8"}))
			},
		},
		{
			name:        "allow addresses non-empty",
			errContains: "allow_ranges",
			mutate: func(cfg *Config) {
				require.NoError(t, cfg.SetAllowAddresses([]string{"10.0.0.1"}))
			},
		},
		{
			name:        "upstream http proxy set",
			errContains: "upstream",
			mutate:      func(cfg *Config) { cfg.UpstreamHttpProxyAddr = "http://proxy.example.com:8080" },
		},
		{
			name:        "upstream https proxy set",
			errContains: "upstream",
			mutate:      func(cfg *Config) { cfg.UpstreamHttpsProxyAddr = "https://proxy.example.com:8443" },
		},
		{
			name:        "upstream proxy selector set",
			errContains: "selector",
			mutate: func(cfg *Config) {
				cfg.UpstreamProxySelector = func(sctx *SmokescreenContext, decision *ACLDecision) string {
					return ""
				}
			},
		},
		{
			name:        "mitm enabled",
			errContains: "mitm",
			mutate: func(cfg *Config) {
				cfg.MitmTLSConfig = func(host string, ctx *goproxy.ProxyCtx) (*tls.Config, error) {
					return nil, nil
				}
			},
		},
		{
			name:        "health not loopback wildcard",
			errContains: "health_listen_address",
			mutate:      func(cfg *Config) { cfg.HealthListenAddress = "0.0.0.0:4751" },
		},
		{
			name:        "health not loopback private",
			errContains: "health_listen_address",
			mutate:      func(cfg *Config) { cfg.HealthListenAddress = "10.0.0.5:4751" },
		},
		{
			name:        "health not loopback no port",
			errContains: "health_listen_address",
			mutate:      func(cfg *Config) { cfg.HealthListenAddress = "127.0.0.1" },
		},
		{
			name:        "health empty",
			errContains: "health_listen_address",
			mutate:      func(cfg *Config) { cfg.HealthListenAddress = "" },
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			cfg := newValidGeoProductionConfig(t)
			tc.mutate(cfg)
			err := cfg.Validate()
			require.Error(t, err, "expected Validate to fail for %q", tc.name)
			require.Contains(t, err.Error(), tc.errContains, "case %q", tc.name)
		})
	}
}

func TestGeoProductionConfigRejectsInvalidKeyFile(t *testing.T) {
	cfg := newValidGeoProductionConfig(t)
	cfg.DeadlineKeysFile = writeDeadlineKeysFile(t, "{not-json")
	err := cfg.Validate()
	require.Error(t, err)
	require.Contains(t, err.Error(), "not valid JSON")
	require.NotContains(t, err.Error(), testSecretBase64URL)

	// A valid-looking but semantically wrong key file is also rejected.
	cfg.DeadlineKeysFile = writeDeadlineKeysFile(t, `{"active_key_id": "x", "keys": {}}`)
	err = cfg.Validate()
	require.Error(t, err)
	require.Contains(t, err.Error(), "keys")
}

func TestGeoProductionConfigLoadsYAML(t *testing.T) {
	keyFile := writeValidDeadlineKeysFile(t)
	content := fmt.Sprintf(
		`require_geo_deadline_header: true
deadline_keys_file: %s
hard_timeout: 8s
disable_keepalives: true
allowed_destination_ports: [80, 443]
health_listen_address: 127.0.0.1:4751
`,
		keyFile,
	)
	path := filepath.Join(t.TempDir(), "smokescreen.yaml")
	require.NoError(t, ioutil.WriteFile(path, []byte(content), 0600))

	cfg, err := LoadConfig(path)
	require.NoError(t, err)
	require.True(t, cfg.RequireGeoDeadlineHeader)
	require.Equal(t, keyFile, cfg.DeadlineKeysFile)
	require.Equal(t, 8*time.Second, cfg.HardTimeout)
	require.True(t, cfg.DisableKeepAlives)
	require.Equal(t, map[uint16]struct{}{80: {}, 443: {}}, cfg.AllowedDestinationPorts)
	require.Equal(t, "127.0.0.1:4751", cfg.HealthListenAddress)

	// Full round trip: YAML -> Config -> Validate must pass.
	require.NoError(t, cfg.Validate())
	require.NotNil(t, cfg.DeadlineKeys)
}

func TestGeoProductionConfigStrictYAMLRejectsDuplicateKeys(t *testing.T) {
	content := `require_geo_deadline_header: true
require_geo_deadline_header: false
hard_timeout: 8s
`
	path := filepath.Join(t.TempDir(), "smokescreen.yaml")
	require.NoError(t, ioutil.WriteFile(path, []byte(content), 0600))

	_, err := LoadConfig(path)
	require.Error(t, err)
}

func TestGeoProductionConfigStrictYAMLRejectsUnknownKeys(t *testing.T) {
	// A misspelled key (hard_timout) must fail LoadConfig: yaml.v2 strict mode
	// (UnmarshalStrict) rejects unknown struct fields, and the strict flag
	// propagates into Config.UnmarshalYAML's nested decode.
	content := `require_geo_deadline_header: true
hard_timout: 8s
`
	path := filepath.Join(t.TempDir(), "smokescreen.yaml")
	require.NoError(t, ioutil.WriteFile(path, []byte(content), 0600))

	_, err := LoadConfig(path)
	require.Error(t, err)
	require.Contains(t, err.Error(), "not found in type")
}

// TestGeoProductionConfigKeepAliveDisabled guarantees the gate keeps
// keep-alives disabled for the proxy transport (design §7.3); the actual
// transport wiring happens in the HTTP deadline task (configureTransport).
func TestGeoProductionConfigKeepAliveDisabled(t *testing.T) {
	cfg := newValidGeoProductionConfig(t)
	require.NoError(t, cfg.Validate())
	require.True(t, cfg.DisableKeepAlives)
}

// The upstream TestConfigValidate valid-case must keep passing now that
// Validate() enforces the production gates; this pins the combination.
func TestGeoProductionConfigCompatibleWithUpstreamValidate(t *testing.T) {
	cfg := newValidGeoProductionConfig(t)
	cfg.RejectResponseHandler = func(resp *http.Response) {}
	require.NoError(t, cfg.Validate())

	cfg.RejectResponseHandlerWithCtx = func(sctx *SmokescreenContext, resp *http.Response) {}
	err := cfg.Validate()
	require.Error(t, err)
	require.Contains(t, err.Error(), "cannot be used together")
}
