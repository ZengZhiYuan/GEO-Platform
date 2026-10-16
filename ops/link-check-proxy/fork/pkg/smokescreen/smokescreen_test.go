//go:build !nounit
// +build !nounit

package smokescreen

import (
	"bufio"
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"io"
	"io/ioutil"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/sirupsen/logrus"
	logrustest "github.com/sirupsen/logrus/hooks/test"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"github.com/stripe/goproxy"
	"github.com/stripe/smokescreen/pkg/smokescreen/conntrack"
	"github.com/stripe/smokescreen/pkg/smokescreen/metrics"
)

var allowRanges = []string{
	"8.8.9.0/24",
	"10.0.1.0/24",
	"172.16.1.0/24",
	"192.168.1.0/24",
	"127.0.1.0/24",
}
var allowAddresses = []string{
	"10.0.0.1:321",
}
var denyRanges = []string{
	"1.1.1.1/32",
}
var denyAddresses = []string{
	"8.8.8.8:321",
}

type testCase struct {
	ip       string
	port     int
	expected ipType
}

func TestClassifyAddr(t *testing.T) {
	a := assert.New(t)

	conf := NewConfig()
	a.NoError(conf.SetDenyRanges(denyRanges))
	a.NoError(conf.SetDenyAddresses(denyAddresses))
	a.NoError(conf.SetAllowRanges(allowRanges))
	a.NoError(conf.SetAllowAddresses(allowAddresses))
	conf.ConnectTimeout = 10 * time.Second
	conf.ExitTimeout = 10 * time.Second
	conf.AdditionalErrorMessageOnDeny = "Proxy denied"
	conf.Port = 4750
	conf.LocalIPs = []net.IP{
		net.ParseIP("127.0.0.1"),
		net.ParseIP("192.168.1.100"),
		net.ParseIP("::1"),
	}

	testIPs := []testCase{
		testCase{"8.8.8.8", 1, ipAllowDefault},
		testCase{"8.8.9.8", 1, ipAllowUserConfigured},

		// Specific blocked networks
		testCase{"10.0.0.1", 1, ipDenyPrivateRange},
		testCase{"10.0.0.1", 321, ipAllowUserConfigured},
		testCase{"10.0.1.1", 1, ipAllowUserConfigured},
		testCase{"172.16.0.1", 1, ipDenyPrivateRange},
		testCase{"172.16.1.1", 1, ipAllowUserConfigured},
		testCase{"192.168.0.1", 1, ipDenyPrivateRange},
		testCase{"192.168.1.1", 1, ipAllowUserConfigured},

		// CGNAT blocked networks (RFC 6598)
		testCase{"100.64.0.1", 1, ipDenyCGNAT},
		testCase{"100.64.0.100", 1, ipDenyCGNAT},
		testCase{"100.127.255.254", 1, ipDenyCGNAT},
		testCase{"100.63.255.254", 1, ipAllowDefault}, // Just outside CGNAT range
		testCase{"100.128.0.1", 1, ipAllowDefault},    // Just outside CGNAT range

		testCase{"8.8.8.8", 321, ipDenyUserConfigured},
		testCase{"1.1.1.1", 1, ipDenyUserConfigured},

		// localhost
		testCase{"127.0.0.1", 1, ipDenyNotGlobalUnicast},
		testCase{"127.255.255.255", 1, ipDenyNotGlobalUnicast},
		testCase{"::1", 1, ipDenyNotGlobalUnicast},
		testCase{"127.0.1.1", 1, ipAllowUserConfigured},

		// ec2 metadata endpoint
		testCase{"169.254.169.254", 1, ipDenyNotGlobalUnicast},

		// Broadcast addresses
		testCase{"255.255.255.255", 1, ipDenyNotGlobalUnicast},
		testCase{"ff02:0:0:0:0:0:0:2", 1, ipDenyNotGlobalUnicast},

		// IPv6 embedding schemes (RFC 6052, RFC 3056, RFC 4380, RFC 4291)
		// NAT64 well-known prefix (64:ff9b::/96) - embeds IPv4 in last 32 bits
		testCase{"64:ff9b::ac1c:5", 1, ipDenyIPv6Embedding},    // 172.28.0.5
		testCase{"64:ff9b::c000:201", 1, ipDenyIPv6Embedding},  // 192.0.2.1
		testCase{"64:ff9b::a00:1", 1, ipDenyIPv6Embedding},     // 10.0.0.1
		testCase{"64:ff9b::808:808", 1, ipDenyIPv6Embedding},   // 8.8.8.8 (public IP in NAT64)
		testCase{"64:ff9b::ffff:ffff", 1, ipDenyIPv6Embedding}, // 255.255.255.255 in NAT64
		// 6to4 prefix (2002::/16) - embeds IPv4 in bits 16-47
		testCase{"2002:c000:201::1", 1, ipDenyIPv6Embedding}, // 192.0.2.1
		testCase{"2002:a00:1::1", 1, ipDenyIPv6Embedding},    // 10.0.0.1
		testCase{"2002:808:808::1", 1, ipDenyIPv6Embedding},  // 8.8.8.8
		// Teredo prefix (2001::/32) - embeds IPv4 addresses
		testCase{"2001:0:4136:e378:8000:63bf:3fff:fdd2", 1, ipDenyIPv6Embedding},
		testCase{"2001:0:1234:5678:9abc:def0:1234:5678", 1, ipDenyIPv6Embedding},

		testCase{"2001:4860:4860::8888", 1, ipAllowDefault}, // Google DNS (not embedding)
		testCase{"2606:4700:4700::1111", 1, ipAllowDefault}, // Cloudflare DNS
		testCase{"64:ff9c::1", 1, ipAllowDefault},           // Outside NAT64 /96 prefix

		// Self-connection detection
		testCase{"127.0.0.1", 4750, ipDenySelfConnection},
		testCase{"192.168.1.100", 4750, ipDenySelfConnection},
		testCase{"::1", 4750, ipDenySelfConnection},
		testCase{"127.0.0.1", 8080, ipDenyNotGlobalUnicast}, // Different port
		testCase{"8.8.8.8", 4750, ipAllowDefault},           // Different IP
	}

	for _, test := range testIPs {
		localIP := net.ParseIP(test.ip)
		if localIP == nil {
			t.Errorf("Could not parse IP from string: %s", test.ip)
			continue
		}
		localAddr := net.TCPAddr{
			IP:   localIP,
			Port: test.port,
		}

		got := classifyAddr(conf, &localAddr)
		if got != test.expected {
			t.Errorf("Misclassified IP (%s:%d): should be %s, but is instead %s.", localIP, test.port, test.expected, got)
		}
	}
}

func TestInitializeSelfConnectionDetection(t *testing.T) {
	r := require.New(t)

	// Save original function and restore after test
	originalGetNetInterfaces := getNetInterfaces
	defer func() {
		getNetInterfaces = originalGetNetInterfaces
	}()

	// Test 1: Empty interfaces - should not error but config.LocalIPs should be empty
	getNetInterfaces = func() ([]net.Interface, error) {
		return []net.Interface{}, nil
	}

	config, err := testConfig("allow-all")
	r.NoError(err)
	err = config.InitializeSelfConnectionDetection()
	r.NoError(err, "should not error even with no interfaces")
	r.NotNil(config.LocalIPs)
	r.Empty(config.LocalIPs, "should have empty LocalIPs when no interfaces")

	// Test 2: Error getting interfaces - should return error
	getNetInterfaces = func() ([]net.Interface, error) {
		return nil, errors.New("mock error getting interfaces")
	}

	config, err = testConfig("allow-all")
	r.NoError(err)
	err = config.InitializeSelfConnectionDetection()
	r.Error(err, "should error when getNetInterfaces fails")
	r.Contains(err.Error(), "failed to get local IPs for self-connection detection")
	r.Nil(config.LocalIPs)

	// Test 3: Normal operation - restore real function
	getNetInterfaces = originalGetNetInterfaces
	config, err = testConfig("allow-all")
	r.NoError(err)
	err = config.InitializeSelfConnectionDetection()
	r.NoError(err)
	r.NotEmpty(config.LocalIPs)

	hasLoopback := false
	for _, ip := range config.LocalIPs {
		if ip.IsLoopback() {
			hasLoopback = true
			break
		}
	}
	r.True(hasLoopback, "should have at least one loopback IP")
}

func TestAddrIsTemporarilyDeferred(t *testing.T) {
	tests := []struct {
		name                   string
		temporarilyDeferredIPs []string
		testIP                 string
		testPort               int
		expected               bool
	}{
		{
			name:                   "IP in deferred list",
			temporarilyDeferredIPs: []string{"192.168.1.1", "10.0.0.1"},
			testIP:                 "192.168.1.1",
			testPort:               80,
			expected:               true,
		},
		{
			name:                   "IP not in deferred list",
			temporarilyDeferredIPs: []string{"192.168.1.1", "10.0.0.1"},
			testIP:                 "192.168.1.2",
			testPort:               80,
			expected:               false,
		},
		{
			name:                   "Empty deferred list",
			temporarilyDeferredIPs: []string{},
			testIP:                 "192.168.1.1",
			testPort:               80,
			expected:               false,
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			addr := &net.TCPAddr{
				IP:   net.ParseIP(tt.testIP),
				Port: tt.testPort,
			}
			result := addrIsTemporarilyDeferred(tt.temporarilyDeferredIPs, addr)
			assert.Equal(t, tt.expected, result)
		})
	}
}

func TestSelectTargetAddr(t *testing.T) {
	tests := []struct {
		name                   string
		ips                    []string
		port                   int
		temporarilyDeferredIPs []string
		allowRanges            []string
		denyRanges             []string
		expectedIP             string
		expectError            bool
		errorContains          string
	}{
		{
			name:        "Select first allowed IP",
			ips:         []string{"8.8.8.8", "8.8.4.4"},
			port:        80,
			expectedIP:  "8.8.8.8",
			expectError: false,
		},
		{
			name:                   "Defer first IP, select second",
			ips:                    []string{"8.8.8.8", "8.8.4.4"},
			port:                   80,
			temporarilyDeferredIPs: []string{"8.8.8.8"},
			expectedIP:             "8.8.4.4",
			expectError:            false,
		},
		{
			name:                   "All IPs deferred, use fallback with priority",
			ips:                    []string{"8.8.8.8", "8.8.4.4"},
			port:                   80,
			temporarilyDeferredIPs: []string{"8.8.4.4", "8.8.8.8"},
			expectedIP:             "8.8.4.4", // Should select first in deferred list
			expectError:            false,
		},
		{
			name:          "All IPs denied",
			ips:           []string{"192.168.1.1", "10.0.0.1"},
			port:          80,
			expectError:   true,
			errorContains: "no valid IP found among resolved addresses",
		},
		{
			name:          "Empty IP list",
			ips:           []string{},
			port:          80,
			expectError:   true,
			errorContains: "no IP addresses to evaluate",
		},
		{
			name:        "Allow private ranges with allowed IP",
			ips:         []string{"192.168.1.1", "8.8.8.8"},
			port:        80,
			allowRanges: []string{"192.168.1.0/24"},
			expectedIP:  "192.168.1.1",
			expectError: false,
		},
		{
			name:        "Deny range blocks first IP, select second",
			ips:         []string{"1.1.1.1", "8.8.8.8"},
			port:        80,
			denyRanges:  []string{"1.1.1.0/24"},
			expectedIP:  "8.8.8.8",
			expectError: false,
		},
		{
			name:                   "Deny range forces fallback to deferred IP",
			ips:                    []string{"1.1.1.1", "8.8.8.8"},
			port:                   80,
			denyRanges:             []string{"1.1.1.0/24"},
			temporarilyDeferredIPs: []string{"8.8.8.8"},
			expectedIP:             "8.8.8.8", // First IP denied by deny range, must use deferred as fallback
			expectError:            false,
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			// Create test config
			config := NewConfig()
			config.Log = logrus.New()
			config.Log.SetLevel(logrus.DebugLevel)

			if len(tt.allowRanges) > 0 {
				err := config.SetAllowRanges(tt.allowRanges)
				require.NoError(t, err)
			}

			if len(tt.denyRanges) > 0 {
				err := config.SetDenyRanges(tt.denyRanges)
				require.NoError(t, err)
			}

			config.TemporarilyDeferredIPs = tt.temporarilyDeferredIPs

			// Convert string IPs to net.IP
			var ips []net.IP
			for _, ipStr := range tt.ips {
				ip := net.ParseIP(ipStr)
				if ip != nil {
					ips = append(ips, ip)
				}
			}

			// Test the function
			selectedAddr, err := selectTargetAddr(config, ips, tt.port)

			if tt.expectError {
				assert.Error(t, err)
				if tt.errorContains != "" {
					assert.Contains(t, err.Error(), tt.errorContains)
				}
			} else {
				assert.NoError(t, err)
				assert.NotNil(t, selectedAddr)
				assert.Equal(t, tt.expectedIP, selectedAddr.IP.String())
				assert.Equal(t, tt.port, selectedAddr.Port)
			}
		})
	}
}

func TestSelectTargetAddrFallbackPriority(t *testing.T) {
	// Create a logger with a test hook
	logger, hook := logrustest.NewNullLogger()
	logger.SetLevel(logrus.InfoLevel)

	config := NewConfig()
	config.Log = logger
	// Set deferred IPs in specific order to test priority
	config.TemporarilyDeferredIPs = []string{"8.8.4.4", "8.8.8.8"}

	// All IPs are deferred, should select based on priority in deferred list
	ips := []net.IP{net.ParseIP("8.8.8.8"), net.ParseIP("8.8.4.4")}

	selectedAddr, err := selectTargetAddr(config, ips, 80)

	require.NoError(t, err)
	// Should select 8.8.4.4 because it's first in the TemporarilyDeferredIPs list
	assert.Equal(t, "8.8.4.4", selectedAddr.IP.String())

	// Check that we have the fallback log entry
	entries := hook.AllEntries()

	var foundFallbackLog bool
	for _, entry := range entries {
		if entry.Data["reason"] == "all lookup IPs are in deferred list" && entry.Data["ip"] == "8.8.4.4" {
			foundFallbackLog = true
		}
	}

	assert.True(t, foundFallbackLog, "Should log fallback selection when all IPs are deferred")
}

func TestUnsafeAllowPrivateRanges(t *testing.T) {
	a := assert.New(t)

	conf := NewConfig()
	a.NoError(conf.SetDenyRanges([]string{"192.168.0.0/24", "10.0.0.0/8"}))
	conf.ConnectTimeout = 10 * time.Second
	conf.ExitTimeout = 10 * time.Second
	conf.AdditionalErrorMessageOnDeny = "Proxy denied"

	conf.UnsafeAllowPrivateRanges = true

	testIPs := []testCase{
		testCase{"8.8.8.8", 1, ipAllowDefault},

		// Specific blocked networks
		testCase{"10.0.0.1", 1, ipDenyUserConfigured},
		testCase{"10.0.0.1", 321, ipDenyUserConfigured},
		testCase{"10.0.1.1", 1, ipDenyUserConfigured},
		testCase{"172.16.0.1", 1, ipAllowDefault},
		testCase{"172.16.1.1", 1, ipAllowDefault},
		testCase{"192.168.0.1", 1, ipDenyUserConfigured},
		testCase{"192.168.1.1", 1, ipAllowDefault},

		// CGNAT blocked networks (RFC 6598) - should still be blocked even with UnsafeAllowPrivateRanges
		testCase{"100.64.0.1", 1, ipDenyCGNAT},
		testCase{"100.64.0.100", 1, ipDenyCGNAT},
		testCase{"100.127.255.254", 1, ipDenyCGNAT},

		// localhost
		testCase{"127.0.0.1", 1, ipDenyNotGlobalUnicast},
		testCase{"127.255.255.255", 1, ipDenyNotGlobalUnicast},
		testCase{"::1", 1, ipDenyNotGlobalUnicast},

		// ec2 metadata endpoint
		testCase{"169.254.169.254", 1, ipDenyNotGlobalUnicast},

		// Broadcast addresses
		testCase{"255.255.255.255", 1, ipDenyNotGlobalUnicast},
		testCase{"ff02:0:0:0:0:0:0:2", 1, ipDenyNotGlobalUnicast},
	}

	for _, test := range testIPs {
		localIP := net.ParseIP(test.ip)
		if localIP == nil {
			t.Errorf("Could not parse IP from string: %s", test.ip)
			continue
		}
		localAddr := net.TCPAddr{
			IP:   localIP,
			Port: test.port,
		}

		got := classifyAddr(conf, &localAddr)
		if got != test.expected {
			t.Errorf("Misclassified IP (%s): should be %s, but is instead %s.", localIP, test.expected, got)
		}
	}

}

// TestClearsErrors tests that we are correctly preserving/removing the X-Smokescreen-Error header.
// This header is used to provide more granular errors to proxy clients, and signals that
// there was an issue connecting to the proxy target.
func TestClearsErrorHeader(t *testing.T) {
	r := require.New(t)

	// For HTTP requests, Smokescreen should ensure successful requests do not include
	// X-Smokescreen-Error, even if they are set by the upstream host.
	t.Run("Clears error header set by upstream", func(t *testing.T) {
		log.SetFlags(log.LstdFlags | log.Lshortfile)

		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		proxySrv := proxyServer(cfg)
		r.NoError(err)
		defer proxySrv.Close()

		// Create a http.Client that uses our proxy
		client, err := proxyClient(proxySrv.URL)
		r.NoError(err)

		// Create a test http.TestServer to serve a response with the error header set.
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set(errorHeader, "foobar")
			w.Header().Set("X-Smokescreen-Test", "yes")
			w.WriteHeader(200)
		}))
		defer srv.Close()

		// Talk "through" the proxy to our malicious upstream that sets the
		// error header.
		resp, err := client.Get(srv.URL)
		r.NoError(err)

		// Should succeed
		if resp.StatusCode != 200 {
			t.Errorf("response had bad status: expected 200, got %d", resp.StatusCode)
		}

		// Verify the error header is not set.
		if h := resp.Header.Get(errorHeader); h != "" {
			t.Errorf("proxy did not strip %q header: %q", errorHeader, h)
		}

		// Verify we did get the other header, to confirm we're talking to the right thing
		if h := resp.Header.Get("X-Smokescreen-Test"); h != "yes" {
			t.Errorf("did not get expected header X-Smokescreen-Test: expected \"yes\", got %q", h)
		}
	})

	// Test that the the error header is preserved when a connection is allowed by the ACL,
	// but the connection fails to be established.
	t.Run("Doesn't clear errors for allowed connections", func(t *testing.T) {
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)

		// Immediately time out to simulate net.Dial timeouts
		cfg.ConnectTimeout = -1

		proxySrv := proxyServer(cfg)
		r.NoError(err)
		defer proxySrv.Close()

		// Create a http.Client that uses our proxy
		client, err := proxyClient(proxySrv.URL)
		r.NoError(err)

		resp, err := client.Get("http://127.0.0.1")
		r.NoError(err)

		// Verify the error header is still set
		h := resp.Header.Get(errorHeader)
		if h == "" {
			t.Errorf("proxy stripped %q header: %q", errorHeader, h)
		}
	})
}

func TestConsistentHostHeader(t *testing.T) {
	r := require.New(t)
	a := assert.New(t)

	hostCh := make(chan string)

	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte("OK"))
		hostCh <- r.Host
	}))
	defer ts.Close()

	// Custom proxy config for the "remote" httptest.NewServer
	conf := NewConfig()
	conf.ConnTracker = conntrack.NewTracker(conf.IdleTimeout, metrics.NewNoOpMetricsClient(), conf.Log, atomic.Value{}, nil)
	err := conf.SetAllowAddresses([]string{"127.0.0.1"})
	r.NoError(err)

	proxy := BuildProxy(conf)
	proxySrv := httptest.NewServer(proxy)

	client, err := proxyClient(proxySrv.URL)
	r.NoError(err)

	req, err := http.NewRequest("GET", ts.URL, nil)
	r.NoError(err)

	expectedHostHeader := req.Host
	go client.Do(req)

	select {
	case receivedHostHeader := <-hostCh:
		a.Equal(expectedHostHeader, receivedHostHeader)
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for client request")
	}
}

func TestClearsTraceIDHeader(t *testing.T) {
	r := require.New(t)
	a := assert.New(t)

	headerCh := make(chan string)
	respCh := make(chan bool)

	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte("OK"))
		headerCh <- r.Header.Get("X-Smokescreen-Trace-ID")
	}))
	defer ts.Close()

	// Custom proxy config for the "remote" httptest.NewServer
	var logHook logrustest.Hook
	conf := NewConfig()
	conf.Log.AddHook(&logHook)
	conf.ConnTracker = conntrack.NewTracker(conf.IdleTimeout, metrics.NewNoOpMetricsClient(), conf.Log, atomic.Value{}, nil)
	err := conf.SetAllowAddresses([]string{"127.0.0.1"})
	r.NoError(err)

	proxy := BuildProxy(conf)
	proxySrv := httptest.NewServer(proxy)

	client, err := proxyClient(proxySrv.URL)
	r.NoError(err)

	req, err := http.NewRequest("GET", ts.URL, nil)
	r.NoError(err)
	req.Header.Set("X-Smokescreen-Trace-ID", "6c4aa514e3da13ef")

	go func() {
		client.Do(req)
		respCh <- true
	}()

	select {
	case receivedTraceIDCh := <-headerCh:
		a.Empty(receivedTraceIDCh)
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for client request")
	}

	select {
	case <-respCh:
		entry := findCanonicalProxyDecision(logHook.AllEntries())
		r.NotNil(entry)
		a.NotEmpty(entry.Data["trace_id"])
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for server response")
	}

}

func TestShuttingDownValue(t *testing.T) {
	a := assert.New(t)

	conf := newValidGeoProductionConfig(t)
	conf.Port = 39381

	quit := make(chan interface{})
	go StartWithConfig(conf, quit)

	// These sleeps are not ideal, but there is a race with checking the
	// ShuttingDown value from these tests. The server has to bootstrap
	// itself with an initial value before it returns false, and has to
	// set the value to true after we send on the quit channel.
	time.Sleep(500 * time.Millisecond)
	a.Equal(false, conf.ShuttingDown.Load())

	quit <- true

	time.Sleep(500 * time.Millisecond)
	a.Equal(true, conf.ShuttingDown.Load())

}

func TestHealthcheck(t *testing.T) {
	r := require.New(t)
	a := assert.New(t)

	healthcheckCh := make(chan string)

	testHealthcheck := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte("OK"))
		healthcheckCh <- "OK"
	})

	conf := NewConfig()

	// We set this here so that we can deterministically test the Healthcheck
	// handler. Otherwise we would have to call StartWithConfig() in a goroutine,
	// which creates a race between the test and the listener accepting
	// connections.
	handler := HealthcheckMiddleware{
		Proxy:       BuildProxy(conf),
		Healthcheck: testHealthcheck,
	}

	server := httptest.NewServer(handler)

	errChan := make(chan error, 1)
	go func() {
		select {
		case healthy := <-healthcheckCh:
			if healthy != "OK" {
				errChan <- fmt.Errorf("healthcheck not OK: %s", healthy)
			}
		case <-time.After(5 * time.Second):
			errChan <- errors.New("timed out waiting for client request")
		}
		close(errChan)
	}()

	resp, err := http.Get(fmt.Sprintf("%s/healthcheck", server.URL))
	r.NoError(err)
	a.Equal(http.StatusOK, resp.StatusCode)

	r.NoError(<-errChan)
}

var invalidHostCases = []struct {
	scheme    string
	proxyType string
}{
	{"http", "http"},
	{"https", "connect"},
}

func TestInvalidHost(t *testing.T) {
	for _, testCase := range invalidHostCases {
		t.Run(testCase.scheme, func(t *testing.T) {
			a := assert.New(t)
			r := require.New(t)

			cfg, err := testConfig("test-trusted-srv")
			require.NoError(t, err)
			logHook := proxyLogHook(cfg)

			proxySrv := proxyServer(cfg)
			defer proxySrv.Close()

			// Create a http.Client that uses our proxy
			client, err := proxyClient(proxySrv.URL)
			r.NoError(err)

			// This hostname does not exist and should never resolve
			resp, err := client.Get(fmt.Sprintf("%s://notarealhost.test", testCase.scheme))
			if testCase.scheme == "https" {
				r.Error(err)
				r.Contains(err.Error(), "Bad gateway")
			} else {
				// Plain HTTP
				r.NoError(err)
				r.Equal(http.StatusBadGateway, resp.StatusCode)

				defer resp.Body.Close()
				b, _ := ioutil.ReadAll(resp.Body)
				r.Contains(string(b), "Failed to resolve remote hostname")
			}

			entry := findCanonicalProxyDecision(logHook.AllEntries())
			r.NotNil(entry)

			if a.Contains(entry.Data, "allow") {
				a.Equal(true, entry.Data["allow"])
			}
			if a.Contains(entry.Data, "error") {
				a.Contains(entry.Data["error"], "no such host")
			}
			if a.Contains(entry.Data, "proxy_type") {
				a.Contains(entry.Data["proxy_type"], testCase.proxyType)
			}
		})
	}
}

func TestErrorHeader(t *testing.T) {
	a := assert.New(t)
	r := require.New(t)

	cfg, err := testConfig("test-trusted-srv")
	require.NoError(t, err)
	logHook := proxyLogHook(cfg)

	proxySrv := proxyServer(cfg)
	defer proxySrv.Close()

	// Create a http.Client that uses our proxy
	client, err := proxyClient(proxySrv.URL)
	r.NoError(err)

	resp, err := client.Get("http://example.com")
	r.NoError(err)
	r.Equal(http.StatusProxyAuthRequired, resp.StatusCode)
	r.NotEmpty(resp.Header.Get("X-Smokescreen-Error"))

	entry := findCanonicalProxyDecision(logHook.AllEntries())
	r.NotNil(entry)

	if a.Contains(entry.Data, "allow") {
		a.Equal(false, entry.Data["allow"])
	}
}

// TestProxyProtocols ensures that both traditional HTTP and CONNECT proxy
// requests Emit the correct CANONICAL-PROXY-DECISION log
func TestProxyProtocols(t *testing.T) {
	a := assert.New(t)
	r := require.New(t)
	t.Run("HTTP proxy", func(t *testing.T) {
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		clientCh := make(chan bool)
		h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.Write([]byte("OK"))
		})

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		logHook := proxyLogHook(cfg)
		proxy := proxyServer(cfg)
		remote := httptest.NewServer(h)
		client, err := proxyClient(proxy.URL)
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		go func() {
			client.Do(req)
			clientCh <- true
		}()
		<-clientCh

		// Metrics should show one successful connection and a corresponding successful
		// DNS request along with its timing metric.
		tmc, ok := cfg.MetricsClient.(*metrics.MockMetricsClient)
		r.True(ok)
		i, err := tmc.GetCount("cn.atpt.total", map[string]string{"success": "true"})
		r.NoError(err)
		r.Equal(i, uint64(1))
		lookups, err := tmc.GetCount("resolver.attempts_total", make(map[string]string))
		r.NoError(err)
		r.Equal(lookups, uint64(1))
		ltime, err := tmc.GetCount("resolver.lookup_time", make(map[string]string))
		r.NoError(err)
		r.Equal(ltime, uint64(1))

		entry := findCanonicalProxyDecision(logHook.AllEntries())
		r.NotNil(entry)

		r.Contains(entry.Data, "proxy_type")
		r.Equal("http", entry.Data["proxy_type"])
	})

	t.Run("CONNECT proxy", func(t *testing.T) {
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		clientCh := make(chan bool)
		serverCh := make(chan bool)
		h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			serverCh <- true
			<-serverCh
			w.Write([]byte("OK"))
		})

		logHook := proxyLogHook(cfg)
		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxy := proxyServer(cfg)
		remote := httptest.NewTLSServer(h)
		client, err := proxyClient(proxy.URL)
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		go func() {
			client.Do(req)
			clientCh <- true
		}()

		<-serverCh
		count := 0
		cfg.ConnTracker.Range(func(k, v interface{}) bool {
			count++
			return true
		})
		a.Equal(1, count, "connTracker should contain one tracked connection")

		serverCh <- true
		<-clientCh

		// Metrics should show one successful connection and a corresponding successful
		// DNS request along with its timing metric.
		tmc, ok := cfg.MetricsClient.(*metrics.MockMetricsClient)
		r.True(ok)
		i, err := tmc.GetCount("cn.atpt.total", map[string]string{"success": "true"})
		r.NoError(err)
		r.Equal(i, uint64(1))
		lookups, err := tmc.GetCount("resolver.attempts_total", make(map[string]string))
		r.NoError(err)
		r.Equal(lookups, uint64(1))
		ltime, err := tmc.GetCount("resolver.lookup_time", make(map[string]string))
		r.NoError(err)
		r.Equal(ltime, uint64(1))

		entry := findCanonicalProxyDecision(logHook.AllEntries())
		r.NotNil(entry)
		r.Contains(entry.Data, "proxy_type")
		r.Equal("connect", entry.Data["proxy_type"])
	})
}

func TestProxyTimeouts(t *testing.T) {
	r := require.New(t)

	h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		time.Sleep(time.Second)
		w.Write([]byte("OK"))
	})

	t.Run("HTTP proxy timeouts", func(t *testing.T) {
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		logHook := proxyLogHook(cfg)
		cfg.IdleTimeout = 100 * time.Millisecond

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxy := proxyServer(cfg)
		remote := httptest.NewServer(h)
		client, err := proxyClient(proxy.URL)
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		resp, _ := client.Do(req)
		r.Equal(http.StatusGatewayTimeout, resp.StatusCode)
		r.NotEqual("", resp.Header.Get(errorHeader))

		entry := findCanonicalProxyDecision(logHook.AllEntries())
		r.NotNil(entry)

		r.Equal("http", entry.Data["proxy_type"])
		r.Contains(entry.Data["error"], "i/o timeout")
		r.Equal(entry.Data["status_code"], 504)
	})

	// This isn't quite correct, as there is some nondeterministic behavior with the way
	// CONNECT timeout errors are surfaced back to Smokescreen from Goproxy. We check
	// for an EOF returned from HTTP client to indicate a connection interruption
	// which in our case represents the timeout.
	//
	// To correctly hook into this, we'd need to pass a Logger from Smokescreen to Goproxy
	// which we have hooks into. This would be able to verify the timeout as errors from
	// each end of the connection pair are logged by Goproxy.
	t.Run("CONNECT proxy timeouts", func(t *testing.T) {
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		logHook := proxyLogHook(cfg)
		cfg.IdleTimeout = 100 * time.Millisecond

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxy := proxyServer(cfg)
		remote := httptest.NewTLSServer(h)
		client, err := proxyClient(proxy.URL)
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		resp, err := client.Do(req)
		r.Nil(resp)
		r.Error(err)
		r.Contains(err.Error(), "EOF")

		cfg.ConnTracker.Wg().Wait()

		// The metrics client records success:true because of the way Goproxy surfaces CONNECT
		// timeouts to Smokescreen; same reasons we test for EOF above.
		tmc, ok := cfg.MetricsClient.(*metrics.MockMetricsClient)
		r.True(ok)
		i, err := tmc.GetCount("cn.atpt.total", map[string]string{"success": "true"})
		r.NoError(err)
		r.Equal(i, uint64(1))

		entry := findCanonicalProxyClose(logHook.AllEntries())
		r.NotNil(entry)
	})

	t.Run("CONNECT proxy dial timeouts", func(t *testing.T) {
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		cfg.ConnectTimeout = -1

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxy := proxyServer(cfg)
		remote := httptest.NewTLSServer(h)
		client, err := proxyClient(proxy.URL)
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		// Go swallows the response as the CONNECT tunnel was never established
		resp, err := client.Do(req)
		r.Nil(resp)
		r.Error(err)
		r.Contains(err.Error(), "Gateway timeout")

		tmc, ok := cfg.MetricsClient.(*metrics.MockMetricsClient)
		r.True(ok)
		i, err := tmc.GetCount("cn.atpt.total", map[string]string{"success": "false"})
		r.NoError(err)
		r.Equal(i, uint64(1))
		i, err = tmc.GetCount("cn.atpt.connect.err", map[string]string{"type": "timeout"})
		r.NoError(err)
		r.Equal(i, uint64(1))
	})

	t.Run("HTTP proxy dial timeouts", func(t *testing.T) {
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		cfg.ConnectTimeout = -1

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxy := proxyServer(cfg)
		remote := httptest.NewServer(h)
		client, err := proxyClient(proxy.URL)
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		resp, _ := client.Do(req)
		r.Equal(http.StatusGatewayTimeout, resp.StatusCode)
		r.NotEqual("", resp.Header.Get(errorHeader))
	})
}

// TestProxyConnectFailure tests that the proxy correctly handles non-timeout connection failures.
// In general, the proxy should respond with "Bad gateway" and record failure statistics
// reflecting the cause of the failure.
func TestProxyConnectFailure(t *testing.T) {
	r := require.New(t)

	h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		time.Sleep(time.Second)
		w.Write([]byte("OK"))
	})

	t.Run("CONNECT proxy dial refused", func(t *testing.T) {
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		// Don't time out immediately
		cfg.ConnectTimeout = time.Minute

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxy := proxyServer(cfg)
		remote := httptest.NewTLSServer(h)
		client, err := proxyClient(proxy.URL)
		r.NoError(err)

		// Shut down the handler so that the proxy won't be able to connect at all
		remote.Close()

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)
		resp, err := client.Do(req)
		r.Nil(resp)
		r.Error(err)
		r.Contains(err.Error(), "Bad gateway")

		tmc, ok := cfg.MetricsClient.(*metrics.MockMetricsClient)
		r.True(ok)
		i, err := tmc.GetCount("cn.atpt.total", map[string]string{"success": "false"})
		r.NoError(err)
		r.Equal(i, uint64(1))
		i, err = tmc.GetCount("cn.atpt.connect.err", map[string]string{"type": "refused"})
		r.NoError(err)
		r.Equal(i, uint64(1))
	})
}

// TestProxyHalfClosed tests that the proxy and proxy client correctly
// closes all connections if the proxy target attempts to half-close
// the TCP connection.
func TestProxyHalfClosed(t *testing.T) {
	r := require.New(t)

	h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hj, ok := w.(http.Hijacker)
		if !ok {
			t.Error("couldn't hijack conn")
		}
		conn, bufrw, err := hj.Hijack()
		if err != nil {
			t.Error(err)
		}

		tlsConn, ok := conn.(*tls.Conn)
		if !ok {
			t.Error("conn did not unwrap to tls.Conn")
		}

		// Send a response
		if _, err := io.WriteString(bufrw, "HTTP/1.1 200 TCP is great!\r\n\r\n"); err != nil {
			t.Errorf("Error responding to client: %s", err)
		}
		bufrw.Flush()
		tlsConn.CloseWrite()
	})

	cfg, err := testConfig("test-local-srv")
	r.NoError(err)
	err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
	r.NoError(err)

	logHook := proxyLogHook(cfg)

	l, err := net.Listen("tcp", "localhost:0")
	r.NoError(err)
	cfg.Listener = l

	proxy := proxyServer(cfg)
	remote := httptest.NewTLSServer(h)
	client, err := proxyClient(proxy.URL)
	r.NoError(err)

	req, err := http.NewRequest("GET", remote.URL, nil)
	r.NoError(err)

	resp, err := client.Do(req)
	r.NoError(err)
	resp.Body.Close()
	r.Equal(http.StatusOK, resp.StatusCode)

	cfg.ConnTracker.Wg().Wait()

	tmc, ok := cfg.MetricsClient.(*metrics.MockMetricsClient)
	r.True(ok)
	i, err := tmc.GetCount("cn.atpt.total", map[string]string{"success": "true"})
	r.NoError(err)
	r.Equal(i, uint64(1))

	entry := findCanonicalProxyClose(logHook.AllEntries())
	r.NotNil(entry)
}

func TestCustomDialTimeout(t *testing.T) {
	r := require.New(t)

	h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		time.Sleep(time.Second)
		w.Write([]byte("OK\n"))
	})

	t.Run("CONNECT proxy custom dial timeouts", func(t *testing.T) {
		var custom = false
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		cfg.ConnectTimeout = -1

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l
		cfg.ProxyDialTimeout = func(ctx context.Context, network, address string, timeout time.Duration) (net.Conn, error) {
			custom = true
			return net.DialTimeout(network, address, timeout)
		}

		proxy := proxyServer(cfg)
		remote := httptest.NewTLSServer(h)
		client, err := proxyClient(proxy.URL)
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		// Go swallows the response as the CONNECT tunnel was never established
		resp, err := client.Do(req)
		r.Nil(resp)
		r.Error(err)
		r.Contains(err.Error(), "Gateway timeout")
		r.Equal(custom, true)

		tmc, ok := cfg.MetricsClient.(*metrics.MockMetricsClient)
		r.True(ok)
		i, err := tmc.GetCount("cn.atpt.total", map[string]string{"success": "false"})
		r.NoError(err)
		r.Equal(i, uint64(1))
		i, err = tmc.GetCount("cn.atpt.connect.err", map[string]string{"type": "timeout"})
		r.NoError(err)
		r.Equal(i, uint64(1))
	})

	t.Run("HTTP proxy custom dial timeouts", func(t *testing.T) {
		var custom = false
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		cfg.ConnectTimeout = -1

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		cfg.ProxyDialTimeout = func(ctx context.Context, network, address string, timeout time.Duration) (net.Conn, error) {
			custom = true
			return net.DialTimeout(network, address, timeout)
		}

		proxy := proxyServer(cfg)
		remote := httptest.NewServer(h)
		client, err := proxyClient(proxy.URL)
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		resp, _ := client.Do(req)
		r.Equal(http.StatusGatewayTimeout, resp.StatusCode)
		r.NotEqual("", resp.Header.Get(errorHeader))

		r.Equal(custom, true)

		tmc, ok := cfg.MetricsClient.(*metrics.MockMetricsClient)
		r.True(ok)
		i, err := tmc.GetCount("cn.atpt.total", map[string]string{"success": "false"})
		r.NoError(err)
		r.Equal(i, uint64(1))
		i, err = tmc.GetCount("cn.atpt.connect.err", map[string]string{"type": "timeout"})
		r.NoError(err)
		r.Equal(i, uint64(1))

	})
}

// Test that Smokescreen calls the custom reject response handler (if defined in the Config struct)
// after every denied request
func TestRejectResponseHandler(t *testing.T) {
	r := require.New(t)
	testHeader := "TestRejectResponseHandlerHeader"

	testSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(200)
		w.Write([]byte("OK"))
	}))
	defer testSrv.Close()

	t.Run("Testing custom reject response handler", func(t *testing.T) {
		cfg, err := testConfig("test-local-srv")

		// set a custom RejectResponseHandler that will set a header on every reject response
		cfg.RejectResponseHandler = func(resp *http.Response) {
			resp.Header.Set(testHeader, "This header is added by the RejectResponseHandler")
		}
		r.NoError(err)

		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		proxySrv := proxyServer(cfg)
		r.NoError(err)
		defer proxySrv.Close()

		// Create a http.Client that uses our proxy
		client, err := proxyClient(proxySrv.URL)
		r.NoError(err)

		// Send a request that should be blocked
		resp, err := client.Get("http://stripe.com")
		r.NoError(err)

		// The RejectResponseHandler should set our custom header
		h := resp.Header.Get(testHeader)
		if h == "" {
			t.Errorf("Expecting header %s to be set by RejectResponseHandler", testHeader)
		}
		// Send a request that should be allowed
		resp, err = client.Get(testSrv.URL)
		r.NoError(err)

		// The header set by our custom reject response handler should not be set
		h = resp.Header.Get(testHeader)
		if h != "" {
			t.Errorf("Expecting header %s to not be set by RejectResponseHandler", testHeader)
		}
	})
}

func TestRejectResponseHandlerWithCtx(t *testing.T) {
	r := require.New(t)
	testHeader := "TestRejectResponseHandlerWithCtxHeader"

	testSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(200)
		w.Write([]byte("OK"))
	}))
	defer testSrv.Close()

	t.Run("Testing custom reject response handler", func(t *testing.T) {
		cfg, err := testConfig("test-local-srv")

		// set a custom RejectResponseHandler that will set a header on every reject response
		cfg.RejectResponseHandlerWithCtx = func(_ *SmokescreenContext, resp *http.Response) {
			resp.Header.Set(testHeader, "This header is added by the RejectResponseHandlerWithCtx")
		}
		r.NoError(err)

		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		proxySrv := proxyServer(cfg)
		r.NoError(err)
		defer proxySrv.Close()

		// Create a http.Client that uses our proxy
		client, err := proxyClient(proxySrv.URL)
		r.NoError(err)

		// Send a request that should be blocked
		resp, err := client.Get("http://stripe.com")
		r.NoError(err)

		// The RejectResponseHandlerWithCtx should set our custom header
		h := resp.Header.Get(testHeader)
		if h == "" {
			t.Errorf("Expecting header %s to be set by RejectResponseHandler", testHeader)
		}
		// Send a request that should be allowed
		resp, err = client.Get(testSrv.URL)
		r.NoError(err)

		// The header set by our custom reject response handler should not be set
		h = resp.Header.Get(testHeader)
		if h != "" {
			t.Errorf("Expecting header %s to not be set by RejectResponseHandler", testHeader)
		}
	})
}

// Test that Smokescreen calls the custom accept response handler (if defined in the Config struct)
// after every accepted request
func TestAcceptResponseHandler(t *testing.T) {
	r := require.New(t)
	testHeader := "TestAcceptResponseHandlerHeader"

	testSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(200)
		w.Write([]byte("OK"))
	}))
	defer testSrv.Close()

	t.Run("Testing custom accept response handler", func(t *testing.T) {
		cfg, err := testConfig("test-local-srv")

		// set a custom AcceptResponseHandler that will set a header on every reject response
		cfg.AcceptResponseHandler = func(_ *SmokescreenContext, resp *http.Response) error {
			resp.Header.Set(testHeader, "This header is added by the AcceptResponseHandler")
			return nil
		}
		r.NoError(err)

		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		proxySrv := proxyServer(cfg)
		r.NoError(err)
		defer proxySrv.Close()

		// Create a http.Client that uses our proxy
		client, err := proxyClient(proxySrv.URL)
		r.NoError(err)

		// Send a request that should be allowed
		resp, err := client.Get(testSrv.URL)
		r.NoError(err)

		// The AcceptResponseHandler should set our custom header
		h := resp.Header.Get(testHeader)
		if h == "" {
			t.Errorf("Expecting header %s to be set by AcceptResponseHandler", testHeader)
		}
		// Send a request that should be blocked
		resp, err = client.Get("http://stripe.com")
		r.NoError(err)

		// The header set by our custom reject response handler should not be set
		h = resp.Header.Get(testHeader)
		if h != "" {
			t.Errorf("Expecting header %s to not be set by AcceptResponseHandler", testHeader)
		}
	})
}

func TestCustomRequestHandler(t *testing.T) {
	r := require.New(t)
	testHeader := "X-Verify-Request-Header"
	h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get(testHeader) != "" {
			w.Write([]byte("header not removed!"))
			return
		}
		w.Write([]byte("OK"))
	})
	customRequestHandler := func(r *http.Request) error {
		header := r.Header.Get(testHeader)
		r.Header.Del(testHeader)
		if header == "" {
			return errors.New("header doesn't exist")
		}
		if header != "valid" {
			return errors.New("invalid header")
		}
		return nil
	}

	t.Run("PostDecisionRequestHandler works for HTTPS", func(t *testing.T) {
		testCases := []struct {
			header        http.Header
			expectedError bool
		}{
			{
				header:        http.Header{testHeader: []string{"valid"}},
				expectedError: false,
			},
			{
				header:        http.Header{testHeader: []string{"invalid"}},
				expectedError: true,
			},
		}
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)
		cfg.PostDecisionRequestHandler = customRequestHandler

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxy := proxyServer(cfg)
		remote := httptest.NewTLSServer(h)
		defer proxy.Close()
		for _, testCase := range testCases {

			client, err := proxyClientWithConnectHeaders(proxy.URL, testCase.header)
			r.NoError(err)

			req, err := http.NewRequest("GET", remote.URL, nil)
			r.NoError(err)
			resp, err := client.Do(req)
			if testCase.expectedError {
				r.Nil(resp)
				r.Contains(err.Error(), "Request rejected by proxy")
			} else {
				r.NoError(err)
				r.Equal(200, resp.StatusCode)
				body, err := ioutil.ReadAll(resp.Body)
				r.NoError(err)
				resp.Body.Close()
				r.Equal([]byte("OK"), body)
			}
		}
	})

	t.Run("PostDecisionRequestHandler works for HTTP", func(t *testing.T) {
		testCases := []struct {
			header        string
			expectedError bool
		}{
			{
				header:        "valid",
				expectedError: false,
			},
			{
				header:        "invalid",
				expectedError: true,
			},
		}
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)
		cfg.PostDecisionRequestHandler = customRequestHandler

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		remote := httptest.NewServer(h)

		proxySrv := proxyServer(cfg)
		r.NoError(err)
		defer proxySrv.Close()

		// Create a http.Client that uses our proxy
		client, err := proxyClient(proxySrv.URL)
		r.NoError(err)

		for _, testCase := range testCases {
			req, err := http.NewRequest("GET", remote.URL, nil)
			r.NoError(err)
			req.Header.Set(testHeader, testCase.header)
			resp, err := client.Do(req)
			if testCase.expectedError {
				r.NoError(err)
				errorMessage := resp.Header.Get("X-Smokescreen-Error")
				r.Contains(errorMessage, "invalid header")

			} else {
				r.NoError(err)
				r.Equal(200, resp.StatusCode)
				body, err := ioutil.ReadAll(resp.Body)
				r.NoError(err)
				resp.Body.Close()
				r.Equal([]byte("OK"), body)

			}
		}
	})
}

func TestCONNECTProxyACLs(t *testing.T) {
	t.Run("Blocks a non-approved proxy when the X-Upstream-Https-Proxy header is set", func(t *testing.T) {
		h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.Write([]byte("OK"))
		})
		r := require.New(t)
		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg, err := testConfig("test-external-connect-proxy-blocked-srv")
		r.NoError(err)
		cfg.Listener = l

		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		internalToStripeProxy := proxyServer(cfg)
		logHook := proxyLogHook(cfg)
		remote := httptest.NewTLSServer(h)

		client, err := proxyClientWithConnectHeaders(internalToStripeProxy.URL, http.Header{"X-Upstream-Https-Proxy": []string{"https://google.com"}})
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		client.Do(req)

		entry := findCanonicalProxyDecision(logHook.AllEntries())
		r.NotNil(entry)
		r.Equal("connect proxy host not allowed in rule", entry.Data["decision_reason"])
		r.Equal("test-external-connect-proxy-blocked-srv", entry.Data["role"])
		r.Equal(false, entry.Data["allow"])
	})

	t.Run("Blocks if proxy can't be parsed when the X-Upstream-Https-Proxy header is set", func(t *testing.T) {
		h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.Write([]byte("OK"))
		})
		r := require.New(t)
		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg, err := testConfig("test-external-connect-proxy-blocked-srv")
		r.NoError(err)
		cfg.Listener = l

		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		internalToStripeProxy := proxyServer(cfg)
		remote := httptest.NewTLSServer(h)

		client, err := proxyClientWithConnectHeaders(internalToStripeProxy.URL, http.Header{"X-Upstream-Https-Proxy": []string{"google.com"}})
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		_, err = client.Do(req)
		r.Error(err)
		r.Contains(err.Error(), "Request rejected by proxy")
	})

	t.Run("Allows an approved proxy when the X-Upstream-Https-Proxy header is set", func(t *testing.T) {
		h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.Write([]byte("OK"))
		})
		r := require.New(t)
		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg, err := testConfig("test-external-connect-proxy-allowed-srv")
		r.NoError(err)
		cfg.Listener = l

		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		proxy := proxyServer(cfg)
		logHook := proxyLogHook(cfg)

		// The External proxy is a HTTPS proxy that will be used to connect to the remote server
		externalProxy := httptest.NewUnstartedServer(BuildProxy(cfg))
		externalProxy.StartTLS()

		remote := httptest.NewTLSServer(h)
		client, err := proxyClientWithConnectHeaders(
			proxy.URL,
			http.Header{
				"X-Upstream-Https-Proxy": []string{"https://param1_username-param2-param3:password@myproxy.com:12345"},
			},
		)
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		client.Do(req)

		entry := findCanonicalProxyDecision(logHook.AllEntries())
		r.NotNil(entry)
		r.Equal("host matched allowed domain in rule", entry.Data["decision_reason"])
		r.Equal("test-external-connect-proxy-allowed-srv", entry.Data["role"])
		r.Equal(true, entry.Data["allow"])
	})

	t.Run("Allows multiple approved proxies when the X-Upstream-Https-Proxy header is set", func(t *testing.T) {
		h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.Write([]byte("OK"))
		})
		r := require.New(t)
		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg, err := testConfig("test-external-connect-proxy-allowed-srv")
		r.NoError(err)
		cfg.Listener = l

		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		proxy := proxyServer(cfg)
		logHook := proxyLogHook(cfg)

		// The External proxy is a HTTPS proxy that will be used to connect to the remote server
		externalProxy := httptest.NewUnstartedServer(BuildProxy(cfg))
		externalProxy.StartTLS()

		remote := httptest.NewTLSServer(h)
		first_client, err := proxyClientWithConnectHeaders(proxy.URL, http.Header{"X-Upstream-Https-Proxy": []string{"https://myproxy.com"}})
		r.NoError(err)

		first_req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		first_client.Do(first_req)

		second_client, err := proxyClientWithConnectHeaders(proxy.URL, http.Header{"X-Upstream-Https-Proxy": []string{"https://myproxy2.com"}})
		r.NoError(err)

		second_req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		second_client.Do(second_req)

		// Filter for only CANONICAL-PROXY-DECISION entries
		var canonicalEntries []*logrus.Entry
		for _, entry := range logHook.AllEntries() {
			if entry.Message == CanonicalProxyDecision {
				canonicalEntries = append(canonicalEntries, entry)
			}
		}
		r.Equal(2, len(canonicalEntries))

		first_entry := canonicalEntries[0]
		second_entry := canonicalEntries[1]
		r.Equal("host matched allowed domain in rule", first_entry.Data["decision_reason"])
		r.Equal("host matched allowed domain in rule", second_entry.Data["decision_reason"])
	})
}

func TestMitm(t *testing.T) {
	t.Run("CONNECT proxy", func(t *testing.T) {
		a := assert.New(t)
		r := require.New(t)

		cfg, err := testConfig("test-mitm")
		r.NoError(err)
		// We use the default test certificates from Goproxy
		mitmCa, err := tls.X509KeyPair(goproxy.CA_CERT, goproxy.CA_KEY)
		r.NoError(err)
		mitmCa.Leaf, err = x509.ParseCertificate(mitmCa.Certificate[0])
		r.NoError(err)
		cfg.MitmTLSConfig = goproxy.TLSConfigFromCA(&mitmCa)
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		clientCh := make(chan bool)
		serverCh := make(chan bool)
		h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			serverCh <- true
			<-serverCh
			// This handlers returns a body with a string containing all the request headers it received.
			var sb strings.Builder
			for name, values := range r.Header {
				for _, value := range values {
					sb.WriteString(name)
					sb.WriteString(": ")
					sb.WriteString(value)
					sb.WriteString(";")
				}
			}
			io.WriteString(w, sb.String())
			w.Write([]byte(sb.String()))
		})

		logHook := proxyLogHook(cfg)
		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxy := BuildProxy(cfg)
		httpProxy := httptest.NewServer(proxy)
		remote := httptest.NewTLSServer(h)
		client, err := proxyClient(httpProxy.URL)
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		go func() {
			resp, err := client.Do(req)
			r.NoError(err)
			body, err := ioutil.ReadAll(resp.Body)
			r.NoError(err)
			resp.Body.Close()
			// We check the response body to see if the Mitm-Header-Inject header was injected by the Mitm handler
			a.Contains(string(body), "Accept-Language: el")
			clientCh <- true
		}()

		<-serverCh
		count := 0
		cfg.ConnTracker.Range(func(k, v interface{}) bool {
			count++
			return true
		})
		a.Equal(1, count, "connTracker should contain one tracked connection")

		serverCh <- true
		<-clientCh

		// Metrics should show one successful connection and two DNS requests:
		// one for CONNECT and one for the MITM GET request (ACL check on new destination)
		tmc, ok := cfg.MetricsClient.(*metrics.MockMetricsClient)
		r.True(ok)
		i, err := tmc.GetCount("cn.atpt.total", map[string]string{"success": "true"})
		r.NoError(err)
		r.Equal(i, uint64(1))
		lookups, err := tmc.GetCount("resolver.attempts_total", make(map[string]string))
		r.NoError(err)
		r.Equal(lookups, uint64(2))
		ltime, err := tmc.GetCount("resolver.lookup_time", make(map[string]string))
		r.NoError(err)
		r.Equal(ltime, uint64(2))

		proxyDecision := findCanonicalProxyDecision(logHook.AllEntries())
		r.NotNil(proxyDecision)
		r.Contains(proxyDecision.Data, "proxy_type")
		r.Equal("connect", proxyDecision.Data["proxy_type"])
		proxy.Tr.CloseIdleConnections()
		// check proxyclose log entry has information about the request headers
		proxyClose := findCanonicalProxyClose(logHook.AllEntries())
		r.NotNil(proxyClose)
		r.Equal("GET", proxyClose.Data["mitm_req_method"])
		r.Contains(proxyClose.Data["mitm_req_url"], "https://127.0.0.1")
		mitmReqHeaders, ok := proxyClose.Data["mitm_req_headers"].(http.Header)
		r.True(ok)
		r.Equal("[REDACTED]", mitmReqHeaders.Get("Accept-Language"))
		r.Equal("Go-http-client/1.1", mitmReqHeaders.Get("User-Agent"))
	})

	t.Run("CONNECT proxy ACL bypass via Host header in MITM mode", func(t *testing.T) {
		a := assert.New(t)
		r := require.New(t)

		cfg, err := testConfig("test-mitm")
		r.NoError(err)

		// Enable MITM mode
		mitmCa, err := tls.X509KeyPair(goproxy.CA_CERT, goproxy.CA_KEY)
		r.NoError(err)
		mitmCa.Leaf, err = x509.ParseCertificate(mitmCa.Certificate[0])
		r.NoError(err)
		cfg.MitmTLSConfig = goproxy.TLSConfigFromCA(&mitmCa)

		// Allow 127.0.0.1 where test server runs
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		// Set up smokescreen proxy
		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxy := BuildProxy(cfg)
		httpProxy := httptest.NewServer(proxy)
		defer httpProxy.Close()

		// Create a test server that will respond to requests
		remote := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.WriteHeader(http.StatusOK)
			io.WriteString(w, "Response from test server")
		}))
		defer remote.Close()

		// Create HTTP client configured to use the proxy
		client, err := proxyClient(httpProxy.URL)
		r.NoError(err)

		req, err := http.NewRequest("GET", remote.URL, nil)
		r.NoError(err)

		// Attempt ACL bypass by setting Host header to a disallowed IP
		// The request URL is 127.0.0.1 (allowed), so initial CONNECT succeeds
		// But the Host header points to 10.0.0.1 (disallowed)
		req.Host = "10.0.0.1:443"

		// Send the request through the proxy
		resp, err := client.Do(req)

		r.NoError(err)
		a.Equal(http.StatusProxyAuthRequired, resp.StatusCode)
	})
}

func TestConfigValidate(t *testing.T) {
	t.Run("Test invalid config", func(t *testing.T) {
		conf := NewConfig()
		conf.ConnectTimeout = 10 * time.Second
		conf.ExitTimeout = 10 * time.Second
		conf.AdditionalErrorMessageOnDeny = "Proxy denied"
		conf.RejectResponseHandlerWithCtx = func(smokescreenContext *SmokescreenContext, response *http.Response) {
			fmt.Println("RejectResponseHandlerWithCtx")
		}
		conf.RejectResponseHandler = func(response *http.Response) {
			fmt.Println("RejectResponseHandler")
		}
		err := conf.Validate()
		require.Error(t, err)

	})

	t.Run("Test valid config", func(t *testing.T) {
		conf := newValidGeoProductionConfig(t)
		conf.ConnectTimeout = 10 * time.Second
		conf.ExitTimeout = 10 * time.Second
		conf.AdditionalErrorMessageOnDeny = "Proxy denied"

		conf.RejectResponseHandler = func(response *http.Response) {
			fmt.Println("RejectResponseHandler")
		}
		err := conf.Validate()
		require.NoError(t, err)

	})
}

func findCanonicalProxyDecision(logs []*logrus.Entry) *logrus.Entry {
	for _, entry := range logs {
		if entry.Message == CanonicalProxyDecision {
			return entry
		}
	}
	return nil
}

func findCanonicalProxyClose(logs []*logrus.Entry) *logrus.Entry {
	for _, entry := range logs {
		if entry.Message == conntrack.CanonicalProxyConnClose {
			return entry
		}
	}
	return nil
}

func testConfig(role string) (*Config, error) {
	conf := NewConfig()

	if err := conf.SetAllowRanges(allowRanges); err != nil {
		return nil, err
	}
	conf.ConnectTimeout = 10 * time.Second
	conf.ExitTimeout = 10 * time.Second
	conf.AdditionalErrorMessageOnDeny = "Proxy denied"
	conf.Resolver = &net.Resolver{}
	conf.SetupEgressAcl("testdata/acl.yaml")
	conf.RoleFromRequest = func(req *http.Request) (string, error) {
		return role, nil
	}

	mc := metrics.NewMockMetricsClient()
	conf.ConnTracker = conntrack.NewTracker(conf.IdleTimeout, mc, conf.Log, atomic.Value{}, nil)
	conf.MetricsClient = mc
	return conf, nil
}

func proxyLogHook(conf *Config) *logrustest.Hook {
	var testHook logrustest.Hook
	conf.Log.AddHook(&testHook)
	return &testHook
}

func proxyServer(conf *Config) *httptest.Server {
	proxy := BuildProxy(conf)
	return httptest.NewServer(proxy)
}

func proxyClient(proxy string) (*http.Client, error) {
	return proxyClientWithConnectHeaders(proxy, nil)
}

func proxyClientWithConnectHeaders(proxy string, proxyConnectHeaders http.Header) (*http.Client, error) {
	proxyUrl, err := url.Parse(proxy)
	if err != nil {
		return nil, err
	}

	return &http.Client{
		Transport: &http.Transport{
			Proxy:                 http.ProxyURL(proxyUrl),
			TLSHandshakeTimeout:   10 * time.Second,
			ExpectContinueTimeout: 1 * time.Second,
			TLSClientConfig:       &tls.Config{InsecureSkipVerify: true},
			ProxyConnectHeader:    proxyConnectHeaders,
		},
	}, nil
}

func TestRoleLoggingInCanonicalProxyDecision(t *testing.T) {
	r := require.New(t)

	testRole := "test-local-srv"

	t.Run("HTTP requests log role", func(t *testing.T) {
		cfg, err := testConfig(testRole)
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		logHook := proxyLogHook(cfg)
		proxySrv := proxyServer(cfg)
		defer proxySrv.Close()

		testSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.WriteHeader(200)
			w.Write([]byte("OK"))
		}))
		defer testSrv.Close()

		client, err := proxyClient(proxySrv.URL)
		r.NoError(err)

		resp, err := client.Get(testSrv.URL)
		r.NoError(err)
		defer resp.Body.Close()

		r.Equal(200, resp.StatusCode)

		proxyDecision := findCanonicalProxyDecision(logHook.AllEntries())
		r.NotNil(proxyDecision, "Should have CANONICAL-PROXY-DECISION log")

		r.Contains(proxyDecision.Data, LogFieldRole, "CANONICAL-PROXY-DECISION should contain role field")
		r.Equal(testRole, proxyDecision.Data[LogFieldRole], "Role should match expected value")

		r.Contains(proxyDecision.Data, "proxy_type")
		r.Equal("http", proxyDecision.Data["proxy_type"])
	})

	t.Run("CONNECT requests log role", func(t *testing.T) {
		cfg, err := testConfig(testRole)
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		logHook := proxyLogHook(cfg)
		proxySrv := proxyServer(cfg)
		defer proxySrv.Close()

		testSrv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.WriteHeader(200)
			w.Write([]byte("OK"))
		}))
		defer testSrv.Close()

		client, err := proxyClient(proxySrv.URL)
		r.NoError(err)

		resp, err := client.Get(testSrv.URL)
		r.NoError(err)
		defer resp.Body.Close()

		r.Equal(200, resp.StatusCode)

		proxyDecision := findCanonicalProxyDecision(logHook.AllEntries())
		r.NotNil(proxyDecision, "Should have CANONICAL-PROXY-DECISION log")

		r.Contains(proxyDecision.Data, LogFieldRole, "CANONICAL-PROXY-DECISION should contain role field")
		r.Equal(testRole, proxyDecision.Data[LogFieldRole], "Role should match expected value")

		r.Contains(proxyDecision.Data, "proxy_type")
		r.Equal("connect", proxyDecision.Data["proxy_type"])
	})
}

func TestMaxConcurrentConnectTunnels(t *testing.T) {
	// Create a slow backend that holds connections open
	slowBackend := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		// Hold the connection open for a bit
		time.Sleep(500 * time.Millisecond)
		w.WriteHeader(200)
		w.Write([]byte("OK"))
	}))
	defer slowBackend.Close()

	t.Run("tunnel limit enforced", func(t *testing.T) {
		r := require.New(t)
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		// Set tunnel limit to 2
		cfg.MaxConcurrentConnectTunnels = 2
		cfg.TunnelLimiter = NewTunnelLimiter(2, cfg)

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxySrv := proxyServer(cfg)
		defer proxySrv.Close()

		// Track results
		var successCount, rejectCount int32
		var wg sync.WaitGroup

		// Try to open 5 concurrent CONNECT tunnels
		for i := 0; i < 5; i++ {
			wg.Add(1)
			go func() {
				defer wg.Done()

				client, err := proxyClient(proxySrv.URL)
				if err != nil {
					t.Logf("Failed to create client: %v", err)
					return
				}
				client.Timeout = 2 * time.Second

				resp, err := client.Get(slowBackend.URL)
				if err != nil {
					// Check if it's a tunnel limit error or rejection
					if strings.Contains(err.Error(), "Too Many Requests") ||
						strings.Contains(err.Error(), "maximum concurrent connect tunnels") ||
						strings.Contains(err.Error(), "Request rejected by proxy") {
						atomic.AddInt32(&rejectCount, 1)
					} else {
						t.Logf("Request error: %v", err)
					}
					return
				}
				defer resp.Body.Close()

				if resp.StatusCode == 200 {
					atomic.AddInt32(&successCount, 1)
				} else if resp.StatusCode == 429 || resp.StatusCode == 407 {
					atomic.AddInt32(&rejectCount, 1)
				}
			}()
		}

		wg.Wait()

		// With limit of 2, we expect at most 2 successes
		// Some requests should be rejected
		t.Logf("Success: %d, Rejected: %d", successCount, rejectCount)
		r.LessOrEqual(int(successCount), 2, "Should not exceed tunnel limit")
		r.Greater(int(rejectCount), 0, "Some requests should be rejected")
	})

	t.Run("tunnel slots released on close", func(t *testing.T) {
		r := require.New(t)
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		// Set tunnel limit to 1
		cfg.MaxConcurrentConnectTunnels = 1
		cfg.TunnelLimiter = NewTunnelLimiter(1, cfg)

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxySrv := proxyServer(cfg)
		defer proxySrv.Close()

		// Quick backend that responds immediately
		quickBackend := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
			w.WriteHeader(200)
			w.Write([]byte("OK"))
		}))
		defer quickBackend.Close()

		// Make sequential requests - they should all succeed because
		// each one completes before the next starts
		for i := 0; i < 3; i++ {
			client, err := proxyClient(proxySrv.URL)
			r.NoError(err)
			client.Timeout = 5 * time.Second

			resp, err := client.Get(quickBackend.URL)
			r.NoError(err, "Request %d should succeed", i)
			resp.Body.Close()
			r.Equal(200, resp.StatusCode, "Request %d should return 200", i)

			// Go 1.26+ 的 Transport 在响应体读完后把隧道连接留在空闲池
			// （不主动关闭），服务端 ConnTracker 等不到 Close；显式关闭
			// 空闲连接以驱动「连接关闭 → 槽位释放」路径。
			client.CloseIdleConnections()

			// Wait for connection to fully close
			cfg.ConnTracker.Wg().Wait()
		}
	})

	t.Run("zero limit means unlimited", func(t *testing.T) {
		r := require.New(t)
		cfg, err := testConfig("test-local-srv")
		r.NoError(err)
		err = cfg.SetAllowAddresses([]string{"127.0.0.1"})
		r.NoError(err)

		// Set tunnel limit to 0 (unlimited)
		cfg.MaxConcurrentConnectTunnels = 0
		cfg.TunnelLimiter = nil // No limiter when unlimited

		l, err := net.Listen("tcp", "localhost:0")
		r.NoError(err)
		cfg.Listener = l

		proxySrv := proxyServer(cfg)
		defer proxySrv.Close()

		// Quick backend
		quickBackend := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
			w.WriteHeader(200)
			w.Write([]byte("OK"))
		}))
		defer quickBackend.Close()

		// Should be able to make many requests
		for i := 0; i < 5; i++ {
			client, err := proxyClient(proxySrv.URL)
			r.NoError(err)

			resp, err := client.Get(quickBackend.URL)
			r.NoError(err, "Request %d should succeed with no limit", i)
			resp.Body.Close()
			r.Equal(200, resp.StatusCode)
		}
	})
}

// ---------- GEO controlled-proxy gate tests (design §6.3 / §7.2 / §7.3) ----------
//
// The GEO gate must run before any ACL evaluation, DNS resolution or dialing:
// deadline signature failures, blocked destination ports and client upstream
// proxy selection are rejected with the resolver and dialer counters at zero,
// for both HTTP and CONNECT proxy requests.

// geoTestClockMs is the fixed clock used for every GEO gate test so deadline
// signatures are deterministic.
const geoTestClockMs = int64(1_000_000_000)

// geoValidDeadlineHeader returns a signature-valid deadline header whose
// signed deadline is 4s in the future of the fixed test clock.
func geoValidDeadlineHeader(t *testing.T) string {
	t.Helper()
	return signDeadlineHeader(t, testKeyID, testSecret(t), testCheckID, geoTestClockMs+4000)
}

// geoExpiredDeadlineHeader returns a correctly signed but already-expired header.
func geoExpiredDeadlineHeader(t *testing.T) string {
	t.Helper()
	return signDeadlineHeader(t, testKeyID, testSecret(t), testCheckID, geoTestClockMs-1000)
}

// geoForgedDeadlineHeader returns a header whose signature does not verify.
func geoForgedDeadlineHeader(t *testing.T) string {
	t.Helper()
	return strings.Join(
		[]string{"v1", testKeyID, testCheckID, strconv.FormatInt(geoTestClockMs+4000, 10), strings.Repeat("0", 64)},
		";",
	)
}

// newGeoGateConfig builds a config with the GEO deadline gate enabled and a
// fixed clock so every signature validation is deterministic. Only ports 80
// and 443 are allowed unless a test adds more to AllowedDestinationPorts.
func newGeoGateConfig(t *testing.T, role string) *Config {
	t.Helper()
	cfg, err := testConfig(role)
	require.NoError(t, err)
	cfg.RequireGeoDeadlineHeader = true
	cfg.DeadlineKeys = testRing(testKeyID, map[string][]byte{testKeyID: testSecret(t)})
	cfg.HardTimeout = GeoDeadlineHardTimeout
	cfg.Now = func() time.Time { return time.UnixMilli(geoTestClockMs) }
	cfg.AllowedDestinationPorts = map[uint16]struct{}{80: {}, 443: {}}
	return cfg
}

// countingResolver returns a fixed set of IPs and counts LookupIP calls.
type countingResolver struct {
	ips     []net.IP
	lookups int32
}

func (r *countingResolver) LookupPort(_ context.Context, _ string, service string) (int, error) {
	return strconv.Atoi(service)
}

func (r *countingResolver) LookupIP(_ context.Context, _, _ string) ([]net.IP, error) {
	atomic.AddInt32(&r.lookups, 1)
	return r.ips, nil
}

// countingDialer returns a ProxyDialTimeout dialer that counts every call and
// always fails; any test hitting it will see the injected error.
func countingDialer(t *testing.T, dials *int32) func(ctx context.Context, network, address string, timeout time.Duration) (net.Conn, error) {
	t.Helper()
	return func(ctx context.Context, network, address string, timeout time.Duration) (net.Conn, error) {
		atomic.AddInt32(dials, 1)
		return nil, errors.New("test dialer must never connect")
	}
}

// portOfURL extracts the port of a running httptest server's URL.
func portOfURL(t *testing.T, rawURL string) int {
	t.Helper()
	u, err := url.Parse(rawURL)
	require.NoError(t, err)
	_, portStr, err := net.SplitHostPort(u.Host)
	require.NoError(t, err)
	port, err := strconv.Atoi(portStr)
	require.NoError(t, err)
	return port
}

// parseIPs converts strings to net.IPs.
func parseIPs(ss ...string) []net.IP {
	ips := make([]net.IP, 0, len(ss))
	for _, s := range ss {
		ips = append(ips, net.ParseIP(s))
	}
	return ips
}

// TestGeoGateRejectsBeforeDNSAndDial pins design §6.3/§7.3: missing, forged or
// expired deadline headers, blocked destination ports and client upstream
// proxy selection are all rejected with no DNS lookup and no dial, for both
// HTTP and CONNECT proxy requests. Rejection semantics: 403 for protocol /
// signature / port / upstream proxy selection and 504 for an expired signed
// deadline; logs carry only the low-cardinality reason.
func TestGeoGateRejectsBeforeDNSAndDial(t *testing.T) {
	valid := geoValidDeadlineHeader(t)

	cases := []struct {
		name           string
		deadlineHeader string
		upstreamHeader string
		target         string // "host:port" used for both http:// and https:// URLs
		httpStatus     int
		connectErr     string // status text surfaced in the CONNECT client error
		reason         string
	}{
		{
			name: "missing deadline", target: "geo-target.test:443",
			httpStatus: http.StatusForbidden, connectErr: "Forbidden",
			reason: string(GeoDeadlineReasonMissingHeader),
		},
		{
			name: "forged signature", deadlineHeader: geoForgedDeadlineHeader(t), target: "geo-target.test:443",
			httpStatus: http.StatusForbidden, connectErr: "Forbidden",
			reason: string(GeoDeadlineReasonInvalidSignature),
		},
		{
			name: "expired deadline", deadlineHeader: geoExpiredDeadlineHeader(t), target: "geo-target.test:443",
			httpStatus: http.StatusGatewayTimeout, connectErr: "Gateway Timeout",
			reason: string(GeoDeadlineReasonExpired),
		},
		{
			name: "blocked port 22", deadlineHeader: valid, target: "geo-target.test:22",
			httpStatus: http.StatusForbidden, connectErr: "Forbidden",
			reason: "blocked_port",
		},
		{
			name: "blocked port 5432", deadlineHeader: valid, target: "geo-target.test:5432",
			httpStatus: http.StatusForbidden, connectErr: "Forbidden",
			reason: "blocked_port",
		},
		{
			name: "blocked port 6379", deadlineHeader: valid, target: "geo-target.test:6379",
			httpStatus: http.StatusForbidden, connectErr: "Forbidden",
			reason: "blocked_port",
		},
		{
			name: "client upstream proxy selection", deadlineHeader: valid,
			upstreamHeader: "https://user:secretpw@proxy.invalid:8443", target: "geo-target.test:443",
			httpStatus: http.StatusForbidden, connectErr: "Forbidden",
			reason: "upstream_proxy_rejected",
		},
	}

	for _, tc := range cases {
		t.Run(tc.name+"/HTTP proxy", func(t *testing.T) {
			cfg := newGeoGateConfig(t, "test-open-srv")
			resolver := &countingResolver{ips: parseIPs("8.8.8.8")}
			cfg.Resolver = resolver
			dials := new(int32)
			cfg.ProxyDialTimeout = countingDialer(t, dials)
			logHook := proxyLogHook(cfg)
			proxySrv := proxyServer(cfg)
			defer proxySrv.Close()
			client, err := proxyClient(proxySrv.URL)
			require.NoError(t, err)

			req, err := http.NewRequest("GET", "http://"+tc.target+"/", nil)
			require.NoError(t, err)
			if tc.deadlineHeader != "" {
				req.Header.Set(GeoDeadlineHeaderName, tc.deadlineHeader)
			}
			if tc.upstreamHeader != "" {
				req.Header.Set("X-Upstream-Https-Proxy", tc.upstreamHeader)
			}

			resp, err := client.Do(req)
			require.NoError(t, err)
			defer resp.Body.Close()
			require.Equal(t, tc.httpStatus, resp.StatusCode)
			body, err := ioutil.ReadAll(resp.Body)
			require.NoError(t, err)
			require.Contains(t, string(body), tc.reason)

			// Design §7.3: rejected before any DNS resolution or dialing.
			require.Equal(t, int32(0), atomic.LoadInt32(&resolver.lookups), "DNS must not be resolved for rejected requests")
			require.Equal(t, int32(0), atomic.LoadInt32(dials), "dialer must not be reached for rejected requests")

			entry := findCanonicalProxyDecision(logHook.AllEntries())
			require.NotNil(t, entry)
			require.Equal(t, tc.reason, entry.Data[LogFieldDecisionReason])
			require.Equal(t, false, entry.Data[LogFieldAllow])
			require.Equal(t, tc.httpStatus, entry.Data["status_code"])
		})

		t.Run(tc.name+"/CONNECT proxy", func(t *testing.T) {
			cfg := newGeoGateConfig(t, "test-open-srv")
			resolver := &countingResolver{ips: parseIPs("8.8.8.8")}
			cfg.Resolver = resolver
			dials := new(int32)
			cfg.ProxyDialTimeout = countingDialer(t, dials)
			logHook := proxyLogHook(cfg)
			proxySrv := proxyServer(cfg)
			defer proxySrv.Close()

			connectHeaders := http.Header{}
			if tc.deadlineHeader != "" {
				connectHeaders.Set(GeoDeadlineHeaderName, tc.deadlineHeader)
			}
			if tc.upstreamHeader != "" {
				connectHeaders.Set("X-Upstream-Https-Proxy", tc.upstreamHeader)
			}
			client, err := proxyClientWithConnectHeaders(proxySrv.URL, connectHeaders)
			require.NoError(t, err)

			req, err := http.NewRequest("GET", "https://"+tc.target+"/", nil)
			require.NoError(t, err)
			resp, err := client.Do(req)
			require.Nil(t, resp)
			require.Error(t, err)
			require.Contains(t, err.Error(), tc.connectErr)

			// Design §7.3: rejected before any DNS resolution or dialing.
			require.Equal(t, int32(0), atomic.LoadInt32(&resolver.lookups), "DNS must not be resolved for rejected requests")
			require.Equal(t, int32(0), atomic.LoadInt32(dials), "dialer must not be reached for rejected requests")

			entry := findCanonicalProxyDecision(logHook.AllEntries())
			require.NotNil(t, entry)
			require.Equal(t, tc.reason, entry.Data[LogFieldDecisionReason])
			require.Equal(t, false, entry.Data[LogFieldAllow])
		})
	}
}

// TestGeoGateDialOnlyClassifiedPublicAddresses pins design §7.1: the dialer
// only ever sees addresses that passed ACL classification. When the resolver
// returns a mix of public and private addresses only the public one is dialed;
// when every returned address is private/CGNAT/loopback/link-local/metadata or
// IPv6-embedded, no dialing happens at all.
func TestGeoGateDialOnlyClassifiedPublicAddresses(t *testing.T) {
	// Live clock: the accepted requests in this test must reach the dialer,
	// so their deadline must be genuinely in the future (the fixed test clock
	// predates Task 7 deadline enforcement and would cut every request).
	valid := geoLiveDeadlineHeader(t, time.Now(), 4*time.Second)

	t.Run("mixed public and private addresses dial the classified public address", func(t *testing.T) {
		cfg := newGeoLiveGateConfig(t, "test-open-srv", GeoDeadlineHardTimeout)
		resolver := &countingResolver{ips: parseIPs("10.0.0.1", "8.8.8.8")}
		cfg.Resolver = resolver
		dials := new(int32)
		var dialed string
		cfg.ProxyDialTimeout = func(ctx context.Context, network, address string, timeout time.Duration) (net.Conn, error) {
			atomic.AddInt32(dials, 1)
			dialed = address
			return nil, errors.New("injected dialer failure")
		}
		proxySrv := proxyServer(cfg)
		defer proxySrv.Close()
		client, err := proxyClient(proxySrv.URL)
		require.NoError(t, err)

		req, err := http.NewRequest("GET", "http://mixed.test:443/", nil)
		require.NoError(t, err)
		req.Header.Set(GeoDeadlineHeaderName, valid)
		resp, err := client.Do(req)
		require.NoError(t, err)
		defer resp.Body.Close()

		require.Equal(t, int32(1), atomic.LoadInt32(&resolver.lookups), "resolver must be queried once")
		require.Equal(t, int32(1), atomic.LoadInt32(dials), "dialer must be reached exactly once")
		require.Equal(t, "8.8.8.8:443", dialed, "dialer must only receive the classified public address")
		require.Equal(t, http.StatusInternalServerError, resp.StatusCode, "injected dialer failure must surface as a 5xx")
	})

	t.Run("CONNECT mixed public and private addresses dial the classified public address", func(t *testing.T) {
		cfg := newGeoLiveGateConfig(t, "test-open-srv", GeoDeadlineHardTimeout)
		resolver := &countingResolver{ips: parseIPs("10.0.0.1", "8.8.8.8")}
		cfg.Resolver = resolver
		dials := new(int32)
		var dialed string
		cfg.ProxyDialTimeout = func(ctx context.Context, network, address string, timeout time.Duration) (net.Conn, error) {
			atomic.AddInt32(dials, 1)
			dialed = address
			return nil, errors.New("injected dialer failure")
		}
		proxySrv := proxyServer(cfg)
		defer proxySrv.Close()

		connectHeaders := http.Header{GeoDeadlineHeaderName: []string{valid}}
		client, err := proxyClientWithConnectHeaders(proxySrv.URL, connectHeaders)
		require.NoError(t, err)

		req, err := http.NewRequest("GET", "https://mixed.test:443/", nil)
		require.NoError(t, err)
		resp, err := client.Do(req)
		require.Nil(t, resp)
		require.Error(t, err)

		require.Equal(t, int32(1), atomic.LoadInt32(&resolver.lookups), "resolver must be queried once")
		require.Equal(t, int32(1), atomic.LoadInt32(dials), "dialer must be reached exactly once")
		require.Equal(t, "8.8.8.8:443", dialed, "dialer must only receive the classified public address")
	})

	classes := []struct {
		name string
		ip   string
	}{
		{name: "private range", ip: "10.0.0.1"},
		{name: "CGNAT range", ip: "100.64.0.1"},
		{name: "loopback", ip: "127.0.0.1"},
		{name: "link-local metadata", ip: "169.254.169.254"},
		{name: "NAT64 IPv6 embedding", ip: "64:ff9b::808:808"},
		{name: "6to4 IPv6 embedding", ip: "2002:808:808::1"},
		{name: "Teredo IPv6 embedding", ip: "2001:0:4136:e378:8000:63bf:3fff:fdd2"},
	}

	for _, cls := range classes {
		t.Run(cls.name+"/HTTP proxy", func(t *testing.T) {
			cfg := newGeoLiveGateConfig(t, "test-open-srv", GeoDeadlineHardTimeout)
			resolver := &countingResolver{ips: parseIPs(cls.ip)}
			cfg.Resolver = resolver
			dials := new(int32)
			cfg.ProxyDialTimeout = countingDialer(t, dials)
			proxySrv := proxyServer(cfg)
			defer proxySrv.Close()
			client, err := proxyClient(proxySrv.URL)
			require.NoError(t, err)

			req, err := http.NewRequest("GET", "http://geo-classify.test:443/", nil)
			require.NoError(t, err)
			req.Header.Set(GeoDeadlineHeaderName, valid)
			resp, err := client.Do(req)
			require.NoError(t, err)
			defer resp.Body.Close()

			require.Equal(t, int32(1), atomic.LoadInt32(&resolver.lookups), "resolver must be queried once")
			require.Equal(t, int32(0), atomic.LoadInt32(dials), "dialer must not be reached for denied addresses")
			require.Equal(t, http.StatusProxyAuthRequired, resp.StatusCode, "denied address must reject with 407")
		})

		t.Run(cls.name+"/CONNECT proxy", func(t *testing.T) {
			cfg := newGeoLiveGateConfig(t, "test-open-srv", GeoDeadlineHardTimeout)
			resolver := &countingResolver{ips: parseIPs(cls.ip)}
			cfg.Resolver = resolver
			dials := new(int32)
			cfg.ProxyDialTimeout = countingDialer(t, dials)
			proxySrv := proxyServer(cfg)
			defer proxySrv.Close()

			connectHeaders := http.Header{GeoDeadlineHeaderName: []string{valid}}
			client, err := proxyClientWithConnectHeaders(proxySrv.URL, connectHeaders)
			require.NoError(t, err)

			req, err := http.NewRequest("GET", "https://geo-classify.test:443/", nil)
			require.NoError(t, err)
			resp, err := client.Do(req)
			require.Nil(t, resp)
			require.Error(t, err)
			require.Contains(t, err.Error(), "Request rejected by proxy")

			require.Equal(t, int32(1), atomic.LoadInt32(&resolver.lookups), "resolver must be queried once")
			require.Equal(t, int32(0), atomic.LoadInt32(dials), "dialer must not be reached for denied addresses")
		})
	}
}

// TestGeoHeaderStripped pins design §6.3.7: the internal deadline header is
// deleted before the request is forwarded, so the target never receives it —
// not even on a redirect hop, where the client re-sends the header.
func TestGeoHeaderStripped(t *testing.T) {
	// Live clock: these requests are accepted and forwarded, so the deadline
	// must be in the future at wall-clock time.
	valid := geoLiveDeadlineHeader(t, time.Now(), 4*time.Second)

	t.Run("HTTP target never receives the deadline header", func(t *testing.T) {
		var mu sync.Mutex
		var sawDeadline []string
		ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			mu.Lock()
			sawDeadline = append(sawDeadline, r.Header.Values(GeoDeadlineHeaderName)...)
			mu.Unlock()
			w.Write([]byte("OK"))
		}))
		defer ts.Close()

		cfg := newGeoLiveGateConfig(t, "test-local-srv", GeoDeadlineHardTimeout)
		require.NoError(t, cfg.SetAllowAddresses([]string{"127.0.0.1"}))
		cfg.AllowedDestinationPorts[uint16(portOfURL(t, ts.URL))] = struct{}{}
		proxySrv := proxyServer(cfg)
		defer proxySrv.Close()
		client, err := proxyClient(proxySrv.URL)
		require.NoError(t, err)

		req, err := http.NewRequest("GET", ts.URL, nil)
		require.NoError(t, err)
		req.Header.Set(GeoDeadlineHeaderName, valid)
		resp, err := client.Do(req)
		require.NoError(t, err)
		defer resp.Body.Close()
		require.Equal(t, 200, resp.StatusCode)

		mu.Lock()
		defer mu.Unlock()
		require.Empty(t, sawDeadline, "target received the internal deadline header")
	})

	t.Run("redirect hops never receive the deadline header", func(t *testing.T) {
		var mu sync.Mutex
		var sawDeadline []string
		record := func(r *http.Request) {
			mu.Lock()
			sawDeadline = append(sawDeadline, r.Header.Values(GeoDeadlineHeaderName)...)
			mu.Unlock()
		}
		final := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			record(r)
			w.Write([]byte("OK"))
		}))
		defer final.Close()
		first := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			record(r)
			http.Redirect(w, r, final.URL, http.StatusFound)
		}))
		defer first.Close()

		cfg := newGeoLiveGateConfig(t, "test-local-srv", GeoDeadlineHardTimeout)
		require.NoError(t, cfg.SetAllowAddresses([]string{"127.0.0.1"}))
		cfg.AllowedDestinationPorts[uint16(portOfURL(t, first.URL))] = struct{}{}
		cfg.AllowedDestinationPorts[uint16(portOfURL(t, final.URL))] = struct{}{}
		proxySrv := proxyServer(cfg)
		defer proxySrv.Close()
		client, err := proxyClient(proxySrv.URL)
		require.NoError(t, err)

		req, err := http.NewRequest("GET", first.URL, nil)
		require.NoError(t, err)
		req.Header.Set(GeoDeadlineHeaderName, valid)
		resp, err := client.Do(req)
		require.NoError(t, err)
		defer resp.Body.Close()
		require.Equal(t, 200, resp.StatusCode)

		mu.Lock()
		defer mu.Unlock()
		require.Empty(t, sawDeadline, "a redirect hop received the internal deadline header")
	})
}

// TestGeoLogsRedacted pins design §6.3.9: captured logs never contain the
// deadline signature, key material, check_id, the URL query or userinfo, for
// both allowed and rejected requests. Debug level is enabled so the removed
// RequestURI-based debug field would be caught if it ever came back.
func TestGeoLogsRedacted(t *testing.T) {
	// Live clock: the allowed request is accepted and forwarded, so the
	// deadline must be in the future at wall-clock time.
	valid := geoLiveDeadlineHeader(t, time.Now(), 4*time.Second)
	headerFields := strings.Split(valid, ";")
	require.Len(t, headerFields, 5)
	signatureHex := headerFields[4]
	checkID := headerFields[2]

	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte("OK"))
	}))
	defer target.Close()

	cfg := newGeoLiveGateConfig(t, "test-local-srv", GeoDeadlineHardTimeout)
	cfg.Log.SetLevel(logrus.DebugLevel)
	require.NoError(t, cfg.SetAllowAddresses([]string{"127.0.0.1"}))
	cfg.AllowedDestinationPorts[uint16(portOfURL(t, target.URL))] = struct{}{}
	logHook := proxyLogHook(cfg)
	proxySrv := proxyServer(cfg)
	defer proxySrv.Close()
	client, err := proxyClient(proxySrv.URL)
	require.NoError(t, err)

	// Allowed request whose URL carries a query with a marker secret.
	req, err := http.NewRequest("GET", target.URL+"?token=super_secret_query_token", nil)
	require.NoError(t, err)
	req.Header.Set(GeoDeadlineHeaderName, valid)
	resp, err := client.Do(req)
	require.NoError(t, err)
	resp.Body.Close()
	require.Equal(t, 200, resp.StatusCode)

	// Allowed CONNECT request, to cover CONNECT-path logs too.
	tlsTarget := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte("OK"))
	}))
	defer tlsTarget.Close()
	cfg.AllowedDestinationPorts[uint16(portOfURL(t, tlsTarget.URL))] = struct{}{}
	connectHeaders := http.Header{GeoDeadlineHeaderName: []string{valid}}
	connectClient, err := proxyClientWithConnectHeaders(proxySrv.URL, connectHeaders)
	require.NoError(t, err)
	resp, err = connectClient.Get(tlsTarget.URL)
	require.NoError(t, err)
	resp.Body.Close()
	require.Equal(t, 200, resp.StatusCode)

	// Rejected request whose upstream proxy header carries userinfo.
	rejected, err := http.NewRequest("GET", target.URL+"/blocked", nil)
	require.NoError(t, err)
	rejected.Header.Set(GeoDeadlineHeaderName, valid)
	rejected.Header.Set("X-Upstream-Https-Proxy", "https://user:secretpw@proxy.invalid:8443")
	resp, err = client.Do(rejected)
	require.NoError(t, err)
	resp.Body.Close()
	require.Equal(t, http.StatusForbidden, resp.StatusCode)

	for _, entry := range logHook.AllEntries() {
		text := fmt.Sprint(entry.Message, entry.Data)
		require.NotContains(t, text, signatureHex, "log entry leaks the deadline signature")
		require.NotContains(t, text, checkID, "log entry leaks the check_id")
		require.NotContains(t, text, testSecretBase64URL, "log entry leaks key material")
		require.NotContains(t, text, valid, "log entry leaks the deadline header")
		require.NotContains(t, text, "super_secret_query_token", "log entry leaks the URL query")
		require.NotContains(t, text, "secretpw", "log entry leaks userinfo")
	}
}

// ---------- Task 7: HTTP and CONNECT fixed hard deadlines ----------

// newGeoLiveGateConfig builds a gate-enabled config that validates against the
// real clock, so the effective deadline of a valid request is
// receivedAt+hardTimeout in wall-clock time.
func newGeoLiveGateConfig(t *testing.T, role string, hardTimeout time.Duration) *Config {
	t.Helper()
	cfg := newGeoGateConfig(t, role)
	cfg.Now = time.Now
	cfg.HardTimeout = hardTimeout
	return cfg
}

// geoLiveDeadlineHeader signs a deadline header whose signed deadline is
// signedFuture in the future relative to now. With the real clock the effective
// deadline is min(signedDeadline, receivedAt+hardTimeout).
func geoLiveDeadlineHeader(t *testing.T, now time.Time, signedFuture time.Duration) string {
	t.Helper()
	return signDeadlineHeader(t, testKeyID, testSecret(t), testCheckID, now.Add(signedFuture).UnixMilli())
}

// deadlineRecordingConn wraps a net.Conn and records every SetDeadline call so
// tests can assert the absolute deadline applied to a connection.
type deadlineRecordingConn struct {
	net.Conn
	mu        sync.Mutex
	deadlines []time.Time
}

func (c *deadlineRecordingConn) SetDeadline(t time.Time) error {
	c.mu.Lock()
	c.deadlines = append(c.deadlines, t)
	c.mu.Unlock()
	return c.Conn.SetDeadline(t)
}

func (c *deadlineRecordingConn) recordedDeadlines() []time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	out := make([]time.Time, len(c.deadlines))
	copy(out, c.deadlines)
	return out
}

// assertInDeadlineWindow asserts the observed event time falls inside the
// window in which the hard deadline may legitimately fire:
// start+hardTimeout-500ms .. start+hardTimeout+2s. The effective deadline is
// receivedAt+hardTimeout with receivedAt >= start, so events must occur no
// earlier than roughly start+hardTimeout; the upper bound absorbs scheduler
// noise. This proves the deadline fired at the hard deadline and not, for
// example, immediately or via an idle timeout.
func assertInDeadlineWindow(t *testing.T, name string, observed, start time.Time, hardTimeout time.Duration) {
	t.Helper()
	windowLower := start.Add(hardTimeout - 500*time.Millisecond)
	windowUpper := start.Add(hardTimeout + 2*time.Second)
	if observed.Before(windowLower) {
		t.Errorf("%s fired too early: %v (must be after %v)", name, observed, windowLower)
	}
	if observed.After(windowUpper) {
		t.Errorf("%s fired too late: %v (must be before %v)", name, observed, windowUpper)
	}
}

// assertDialTimeoutIsBoundedByDeadline asserts the dial timeout passed by
// dialContext is min(ConnectTimeout, remaining-to-deadline): close to the
// remaining hardTimeout budget (a few hundred ms of slack for local setup),
// and nowhere near the unbound ConnectTimeout of 10s used by testConfig.
func assertDialTimeoutIsBoundedByDeadline(t *testing.T, name string, dialTimeout, hardTimeout time.Duration) {
	t.Helper()
	if dialTimeout < hardTimeout/2 || dialTimeout > hardTimeout+hardTimeout/2 {
		t.Errorf("%s dial timeout %v must be min(ConnectTimeout, remaining) ~= hardTimeout %v", name, dialTimeout, hardTimeout)
	}
}

// hostOfURL extracts the host:port of a running httptest server's URL.
func hostOfURL(t *testing.T, rawURL string) string {
	t.Helper()
	u, err := url.Parse(rawURL)
	require.NoError(t, err)
	return u.Host
}

// openConnectTunnel opens a raw CONNECT tunnel through the proxy at proxyAddr
// to targetAddr, presenting the given GEO deadline header, and returns the
// client connection plus a buffered reader that must be used for tunnel reads
// (it may already have buffered tunnel bytes ahead of the CONNECT response).
func openConnectTunnel(t *testing.T, proxyAddr, targetAddr, deadlineHeader string) (net.Conn, *bufio.Reader) {
	t.Helper()
	conn, err := net.Dial("tcp", proxyAddr)
	require.NoError(t, err)
	req, err := http.NewRequest("CONNECT", "http://"+targetAddr, nil)
	require.NoError(t, err)
	req.Header.Set(GeoDeadlineHeaderName, deadlineHeader)
	require.NoError(t, req.Write(conn))
	br := bufio.NewReader(conn)
	resp, err := http.ReadResponse(br, req)
	require.NoError(t, err)
	require.Equal(t, http.StatusOK, resp.StatusCode)
	return conn, br
}

// TestGeoConfigureTransportDisableKeepAlives pins the task-5 Minor 3 anchor
// (design §7.3): configureTransport must wire DisableKeepAlives from the
// config so a connection whose hard deadline expired is never reused by a
// later request.
func TestGeoConfigureTransportDisableKeepAlives(t *testing.T) {
	for _, tc := range []struct {
		name string
		keep bool
	}{
		{"keep-alive disabled when gate requires it", true},
		{"keep-alive left enabled by default", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			cfg, err := testConfig("test-local-srv")
			require.NoError(t, err)
			cfg.DisableKeepAlives = tc.keep
			proxy := BuildProxy(cfg)
			require.Equal(t, tc.keep, proxy.Tr.DisableKeepAlives,
				"configureTransport must wire DisableKeepAlives from the config")
		})
	}
}

// TestGeoHTTPHardDeadline pins design §6.3/§7.3 for traditional HTTP proxy
// requests: a valid GEO deadline header turns the round trip into a hard
// deadline. The dial must observe the request context carrying the deadline
// and use min(ConnectTimeout, remaining); a response body that keeps
// trickling bytes must still fail at the deadline (trickle bytes must NOT
// refresh the budget); at the deadline the body is closed, the upstream
// connection is closed, the request concurrency slot is released and a
// subsequent request succeeds on a fresh connection.
func TestGeoHTTPHardDeadline(t *testing.T) {
	const hardTimeout = time.Second

	// trickleServer writes response bytes forever every ~100ms and reports
	// the moment the client side stops reading (the proxy closed the
	// connection).
	newTrickleServer := func(closed chan<- time.Time) *httptest.Server {
		return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
			w.WriteHeader(http.StatusOK)
			fl, ok := w.(http.Flusher)
			if !ok {
				return
			}
			buf := bytes.Repeat([]byte("x"), 128)
			for {
				if _, err := w.Write(buf); err != nil {
					closed <- time.Now()
					return
				}
				fl.Flush()
				time.Sleep(100 * time.Millisecond)
			}
		}))
	}

	t.Run("slow trickling body cannot refresh the budget", func(t *testing.T) {
		r := require.New(t)

		upstreamClosed := make(chan time.Time, 1)
		trickle := newTrickleServer(upstreamClosed)
		defer trickle.Close()

		cfg := newGeoLiveGateConfig(t, "test-local-srv", hardTimeout)
		r.NoError(cfg.SetAllowAddresses([]string{"127.0.0.1"}))
		cfg.AllowedDestinationPorts[uint16(portOfURL(t, trickle.URL))] = struct{}{}
		cfg.DisableKeepAlives = true // the production gate requires this
		cfg.MaxConcurrentRequests = 1

		// Recording dialer: capture the hard deadline as observed through the
		// request context and the dial timeout dialContext passes down. Since
		// Go 1.23 the net/http transport dials with context.WithoutCancel
		// ("net/http: don't cancel Dials when requests are canceled",
		// golang/go#59017, commit 334ce510), which strips the deadline from
		// the dial context while retaining its values; the deadline must
		// therefore be observed through the carried ProxyCtx value (the
		// mechanism dialContext actually uses) rather than ctx.Deadline().
		// The recorded deadline is the same time.Time the fork binds to the
		// request context in rtFn (context.WithDeadline(ctx, geoDeadline)),
		// so the window assertions below are unchanged.
		//
		// The rtFn binding layer itself is pinned through GeoDeadlineBindHook
		// (defense in depth): the dial cannot observe the request-context
		// deadline binding directly, so the test asserts through the hook that
		// rtFn really bound the deadline onto the request context.
		var dialMu sync.Mutex
		var dialTimeouts []time.Duration
		var dialCtxDeadlines []time.Time
		cfg.ProxyDialTimeout = func(ctx context.Context, network, address string, timeout time.Duration) (net.Conn, error) {
			dialMu.Lock()
			dialTimeouts = append(dialTimeouts, timeout)
			if pctx, ok := proxyContext(ctx); ok {
				if sctx, ok := pctx.UserData.(*SmokescreenContext); ok {
					dialCtxDeadlines = append(dialCtxDeadlines, sctx.GeoDeadline)
				}
			}
			dialMu.Unlock()
			return net.DialTimeout(network, address, timeout)
		}

		var bindMu sync.Mutex
		bindCtxDeadlineBound := false
		cfg.GeoDeadlineBindHook = func(ctx context.Context) {
			_, hasDeadline := ctx.Deadline()
			bindMu.Lock()
			if hasDeadline {
				bindCtxDeadlineBound = true
			}
			bindMu.Unlock()
		}

		rl := NewRateLimitedHandler(BuildProxy(cfg), cfg)
		proxySrv := httptest.NewServer(rl)
		defer proxySrv.Close()
		client, err := proxyClient(proxySrv.URL)
		r.NoError(err)

		start := time.Now()
		req, err := http.NewRequest("GET", trickle.URL, nil)
		r.NoError(err)
		req.Header.Set(GeoDeadlineHeaderName, geoLiveDeadlineHeader(t, start, 2*hardTimeout))

		resp, err := client.Do(req)
		r.NoError(err)
		defer resp.Body.Close()
		r.Equal(http.StatusOK, resp.StatusCode)

		// Keep reading the trickling body: the proxy must end the response at
		// the hard deadline even though bytes keep flowing (reads must not
		// refresh the budget). Asserted first so a missing deadline binding
		// fails right here. The client observes a clean end (the proxy's
		// net/http server finalizes the chunked response when the goproxy
		// handler returns at the deadline), so the assertion is on the read
		// termination time, not on an error.
		readAtCh := make(chan time.Time, 1)
		go func() {
			_, _ = ioutil.ReadAll(resp.Body)
			readAtCh <- time.Now()
		}()

		var readAt time.Time
		select {
		case readAt = <-readAtCh:
		case <-time.After(4 * time.Second):
			trickle.CloseClientConnections()
			t.Fatal("trickling response body kept flowing past the hard deadline; reads must not refresh the budget")
		}
		assertInDeadlineWindow(t, "body read end", readAt, start, hardTimeout)

		// The dial must observe the request context carrying the absolute
		// hard deadline, and the dial timeout must be bounded by it.
		dialMu.Lock()
		r.Len(dialCtxDeadlines, 1, "dial must observe the request context carrying the hard deadline")
		r.Len(dialTimeouts, 1)
		dialCtxDeadline := dialCtxDeadlines[0]
		dialTimeout := dialTimeouts[0]
		dialMu.Unlock()
		assertInDeadlineWindow(t, "request-context deadline", dialCtxDeadline, start, hardTimeout)
		assertDialTimeoutIsBoundedByDeadline(t, "request-context", dialTimeout, hardTimeout)

		// rtFn binding layer (defense in depth): the request context handed to
		// the transport must actually carry the deadline binding. The dial
		// cannot observe this directly (WithoutCancel strips it), so it is
		// pinned through GeoDeadlineBindHook; a mutation that deletes the rtFn
		// context.WithDeadline binding fails here.
		bindMu.Lock()
		r.True(bindCtxDeadlineBound, "rtFn must bind the hard deadline onto the request context (GeoDeadlineBindHook observed no deadline)")
		bindMu.Unlock()

		// The proxy must have closed the upstream connection at the deadline.
		select {
		case upClosedAt := <-upstreamClosed:
			assertInDeadlineWindow(t, "upstream connection close", upClosedAt, start, hardTimeout)
		case <-time.After(2 * time.Second):
			t.Fatal("upstream trickle connection was not closed at the hard deadline")
		}

		// The request concurrency slot must be released once the handler
		// returns, and a subsequent request must succeed on a fresh
		// connection (no reuse of the deadline-killed connection).
		require.Eventually(t, func() bool {
			return atomic.LoadInt64(&rl.currentConcurrentRequests) == 0
		}, 3*time.Second, 20*time.Millisecond)

		quick := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
			w.WriteHeader(http.StatusOK)
			w.Write([]byte("OK"))
		}))
		defer quick.Close()
		cfg.AllowedDestinationPorts[uint16(portOfURL(t, quick.URL))] = struct{}{}

		req2, err := http.NewRequest("GET", quick.URL, nil)
		r.NoError(err)
		req2.Header.Set(GeoDeadlineHeaderName, geoLiveDeadlineHeader(t, time.Now(), 2*hardTimeout))
		resp2, err := client.Do(req2)
		r.NoError(err)
		defer resp2.Body.Close()
		r.Equal(http.StatusOK, resp2.StatusCode, "second request must succeed once the slot was released")
	})
}

// TestGeoConnectHardDeadline pins design §7.3 for CONNECT tunnels: the proxy
// client connection and the upstream connection must both receive the same
// absolute SetDeadline, the tunnel must be cut at that deadline in both
// directions, and the tunnel limiter slot must be returned. Covers three
// traffic patterns: the client continuously uploading, the target
// continuously downloading, and both sides silent (idle reads must not
// refresh the budget either).
func TestGeoConnectHardDeadline(t *testing.T) {
	const hardTimeout = time.Second

	for _, tc := range []struct {
		name string
		// targetSide runs on the accepted upstream connection, clientSide on
		// the proxy client connection; each reports the moment its side of
		// the tunnel failed.
		targetSide func(c net.Conn, done chan<- time.Time)
		clientSide func(conn net.Conn, br *bufio.Reader, done chan<- time.Time)
	}{
		{
			name: "client keeps uploading, target keeps reading",
			targetSide: func(c net.Conn, done chan<- time.Time) {
				// The proxy closes the upstream conn at the deadline; the
				// target observes the cut as an error OR a clean EOF.
				_, _ = io.Copy(io.Discard, c)
				done <- time.Now()
				c.Close()
			},
			clientSide: func(conn net.Conn, br *bufio.Reader, done chan<- time.Time) {
				buf := bytes.Repeat([]byte("u"), 4096)
				for {
					if _, err := conn.Write(buf); err != nil {
						done <- time.Now()
						return
					}
					time.Sleep(20 * time.Millisecond)
				}
			},
		},
		{
			name: "target keeps downloading, client keeps reading",
			targetSide: func(c net.Conn, done chan<- time.Time) {
				buf := bytes.Repeat([]byte("d"), 4096)
				for {
					if _, err := c.Write(buf); err != nil {
						done <- time.Now()
						return
					}
					time.Sleep(20 * time.Millisecond)
				}
			},
			clientSide: func(conn net.Conn, br *bufio.Reader, done chan<- time.Time) {
				buf := make([]byte, 4096)
				for {
					if _, err := br.Read(buf); err != nil {
						done <- time.Now()
						return
					}
				}
			},
		},
		{
			name: "both sides silent, idle reads must not refresh the budget",
			targetSide: func(c net.Conn, done chan<- time.Time) {
				buf := make([]byte, 4096)
				if _, err := c.Read(buf); err != nil {
					done <- time.Now()
				}
				c.Close()
			},
			clientSide: func(conn net.Conn, br *bufio.Reader, done chan<- time.Time) {
				buf := make([]byte, 4096)
				if _, err := br.Read(buf); err != nil {
					done <- time.Now()
				}
			},
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := require.New(t)

			targetLn, err := net.Listen("tcp", "127.0.0.1:0")
			r.NoError(err)
			defer targetLn.Close()
			targetDone := make(chan time.Time, 1)
			go func() {
				c, err := targetLn.Accept()
				if err != nil {
					return
				}
				tc.targetSide(c, targetDone)
			}()

			cfg := newGeoLiveGateConfig(t, "test-local-srv", hardTimeout)
			r.NoError(cfg.SetAllowAddresses([]string{"127.0.0.1"}))
			_, portStr, err := net.SplitHostPort(targetLn.Addr().String())
			r.NoError(err)
			targetPort, err := strconv.Atoi(portStr)
			r.NoError(err)
			cfg.AllowedDestinationPorts[uint16(targetPort)] = struct{}{}
			cfg.MaxConcurrentConnectTunnels = 1
			cfg.TunnelLimiter = NewTunnelLimiter(1, cfg)

			// Recording upstream dialer: capture the dial timeout and the
			// absolute SetDeadline applied to the upstream connection.
			var dialMu sync.Mutex
			var dialTimeouts []time.Duration
			var upstreamRec *deadlineRecordingConn
			cfg.ProxyDialTimeout = func(ctx context.Context, network, address string, timeout time.Duration) (net.Conn, error) {
				dialMu.Lock()
				dialTimeouts = append(dialTimeouts, timeout)
				dialMu.Unlock()
				raw, err := net.DialTimeout(network, address, timeout)
				if err != nil {
					return nil, err
				}
				upstreamRec = &deadlineRecordingConn{Conn: raw}
				return upstreamRec, nil
			}

			proxy := BuildProxy(cfg)
			// White-box wrapper: record the absolute SetDeadline applied to
			// the CONNECT client connection (new goproxy signature).
			origClientHandler := proxy.ConnectClientConnHandler
			var clientRec *deadlineRecordingConn
			proxy.ConnectClientConnHandler = func(pctx *goproxy.ProxyCtx, conn net.Conn) net.Conn {
				if origClientHandler == nil {
					return conn
				}
				clientRec = &deadlineRecordingConn{Conn: conn}
				return origClientHandler(pctx, clientRec)
			}
			proxySrv := httptest.NewServer(proxy)
			defer proxySrv.Close()

			start := time.Now()
			tunnel, br := openConnectTunnel(t, hostOfURL(t, proxySrv.URL), targetLn.Addr().String(),
				geoLiveDeadlineHeader(t, start, 2*hardTimeout))
			defer tunnel.Close()

			clientDone := make(chan time.Time, 1)
			go tc.clientSide(tunnel, br, clientDone)

			// Both ends of the tunnel must fail at the hard deadline.
			select {
			case at := <-clientDone:
				assertInDeadlineWindow(t, "client-side tunnel failure", at, start, hardTimeout)
			case <-time.After(6 * time.Second):
				t.Fatal("tunnel was not cut at the hard deadline (client side)")
			}
			select {
			case at := <-targetDone:
				assertInDeadlineWindow(t, "target-side tunnel failure", at, start, hardTimeout)
			case <-time.After(2 * time.Second):
				t.Fatal("tunnel was not cut at the hard deadline (target side)")
			}

			dialMu.Lock()
			r.Len(dialTimeouts, 1)
			dialTimeout := dialTimeouts[0]
			dialMu.Unlock()

			r.Len(upstreamRec.recordedDeadlines(), 1, "upstream connection must get exactly one absolute SetDeadline")
			upstreamDeadline := upstreamRec.recordedDeadlines()[0]
			r.Len(clientRec.recordedDeadlines(), 1, "proxy client connection must get exactly one absolute SetDeadline")
			clientDeadline := clientRec.recordedDeadlines()[0]

			// The same absolute deadline on both ends of the tunnel.
			if diff := clientDeadline.Sub(upstreamDeadline); diff > 500*time.Millisecond || diff < -500*time.Millisecond {
				t.Errorf("client and upstream deadlines differ: client=%v upstream=%v", clientDeadline, upstreamDeadline)
			}
			assertInDeadlineWindow(t, "client connection deadline", clientDeadline, start, hardTimeout)
			assertInDeadlineWindow(t, "upstream connection deadline", upstreamDeadline, start, hardTimeout)
			assertDialTimeoutIsBoundedByDeadline(t, "upstream", dialTimeout, hardTimeout)

			// The tunnel limiter slot must be returned once the tunnel dies.
			require.Eventually(t, func() bool {
				return cfg.TunnelLimiter.ActiveCount() == 0
			}, 3*time.Second, 20*time.Millisecond)
		})
	}
}

// ---------- Task 8: controlled-proxy metrics (design §11) ----------

// TestGeoGateRejectedMetricCounted pins the Task 6 Minor 3 anchor: every gate
// rejection increments geo.gate.rejected tagged with the low-cardinality
// reason, on both HTTP and CONNECT proxy paths, before any DNS or dialing.
// Each rejected request also counts against requests.total.
func TestGeoGateRejectedMetricCounted(t *testing.T) {
	valid := geoValidDeadlineHeader(t)
	cases := []struct {
		name           string
		deadlineHeader string
		upstreamHeader string
		target         string
		httpStatus     int
		reason         string
	}{
		{name: "missing deadline", target: "geo-target.test:443", httpStatus: http.StatusForbidden, reason: string(GeoDeadlineReasonMissingHeader)},
		{name: "invalid signature", deadlineHeader: geoForgedDeadlineHeader(t), target: "geo-target.test:443", httpStatus: http.StatusForbidden, reason: string(GeoDeadlineReasonInvalidSignature)},
		{name: "expired deadline", deadlineHeader: geoExpiredDeadlineHeader(t), target: "geo-target.test:443", httpStatus: http.StatusGatewayTimeout, reason: string(GeoDeadlineReasonExpired)},
		{name: "blocked port", deadlineHeader: valid, target: "geo-target.test:22", httpStatus: http.StatusForbidden, reason: geoRejectReasonBlockedPort},
		{name: "client upstream proxy selection", deadlineHeader: valid, upstreamHeader: "https://proxy.invalid:8443", target: "geo-target.test:443", httpStatus: http.StatusForbidden, reason: geoRejectReasonUpstreamProxy},
	}

	for _, tc := range cases {
		t.Run(tc.name+"/HTTP proxy", func(t *testing.T) {
			cfg := newGeoGateConfig(t, "test-open-srv")
			cfg.Resolver = &countingResolver{ips: parseIPs("8.8.8.8")}
			dials := new(int32)
			cfg.ProxyDialTimeout = countingDialer(t, dials)
			proxySrv := proxyServer(cfg)
			defer proxySrv.Close()
			client, err := proxyClient(proxySrv.URL)
			require.NoError(t, err)

			req, err := http.NewRequest("GET", "http://"+tc.target+"/", nil)
			require.NoError(t, err)
			if tc.deadlineHeader != "" {
				req.Header.Set(GeoDeadlineHeaderName, tc.deadlineHeader)
			}
			if tc.upstreamHeader != "" {
				req.Header.Set("X-Upstream-Https-Proxy", tc.upstreamHeader)
			}
			resp, err := client.Do(req)
			require.NoError(t, err)
			resp.Body.Close()
			require.Equal(t, tc.httpStatus, resp.StatusCode)

			mc := cfg.MetricsClient.(*metrics.MockMetricsClient)
			count, err := mc.GetCount("geo.gate.rejected", map[string]string{"reason": tc.reason})
			require.NoError(t, err, "geo.gate.rejected{reason=%q} must be emitted", tc.reason)
			require.Equal(t, uint64(1), count)
			total, err := mc.GetCount("requests.total", map[string]string{})
			require.NoError(t, err)
			require.Equal(t, uint64(1), total)
		})

		t.Run(tc.name+"/CONNECT proxy", func(t *testing.T) {
			cfg := newGeoGateConfig(t, "test-open-srv")
			cfg.Resolver = &countingResolver{ips: parseIPs("8.8.8.8")}
			dials := new(int32)
			cfg.ProxyDialTimeout = countingDialer(t, dials)
			proxySrv := proxyServer(cfg)
			defer proxySrv.Close()

			connectHeaders := http.Header{}
			if tc.deadlineHeader != "" {
				connectHeaders.Set(GeoDeadlineHeaderName, tc.deadlineHeader)
			}
			if tc.upstreamHeader != "" {
				connectHeaders.Set("X-Upstream-Https-Proxy", tc.upstreamHeader)
			}
			client, err := proxyClientWithConnectHeaders(proxySrv.URL, connectHeaders)
			require.NoError(t, err)
			req, err := http.NewRequest("GET", "https://"+tc.target+"/", nil)
			require.NoError(t, err)
			resp, err := client.Do(req)
			require.Nil(t, resp)
			require.Error(t, err)

			mc := cfg.MetricsClient.(*metrics.MockMetricsClient)
			count, err := mc.GetCount("geo.gate.rejected", map[string]string{"reason": tc.reason})
			require.NoError(t, err, "geo.gate.rejected{reason=%q} must be emitted", tc.reason)
			require.Equal(t, uint64(1), count)
			total, err := mc.GetCount("requests.total", map[string]string{})
			require.NoError(t, err)
			require.Equal(t, uint64(1), total)
		})
	}
}

// TestRequestsTotalCounted pins the design §11 request-total counter on both
// proxy entry points: a traditional HTTP proxy request and a CONNECT tunnel
// each increment requests.total exactly once.
func TestRequestsTotalCounted(t *testing.T) {
	cfg, err := testConfig("test-local-srv")
	require.NoError(t, err)
	require.NoError(t, cfg.SetAllowAddresses([]string{"127.0.0.1"}))
	proxySrv := proxyServer(cfg)
	defer proxySrv.Close()
	client, err := proxyClient(proxySrv.URL)
	require.NoError(t, err)

	// Traditional HTTP proxy request.
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(200)
	}))
	defer backend.Close()
	resp, err := client.Get(backend.URL)
	require.NoError(t, err)
	resp.Body.Close()
	require.Equal(t, 200, resp.StatusCode)

	mc := cfg.MetricsClient.(*metrics.MockMetricsClient)
	count, err := mc.GetCount("requests.total", map[string]string{})
	require.NoError(t, err)
	require.Equal(t, uint64(1), count)

	// CONNECT tunnel request (HTTPS target through the proxy).
	tlsBackend := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(200)
	}))
	defer tlsBackend.Close()
	resp, err = client.Get(tlsBackend.URL)
	require.NoError(t, err)
	resp.Body.Close()
	require.Equal(t, 200, resp.StatusCode)

	count, err = mc.GetCount("requests.total", map[string]string{})
	require.NoError(t, err)
	require.Equal(t, uint64(2), count)
}

// TestGeoDialTimeoutCountingBoundToDeadlineBudget pins the design §11 dial
// counting semantics: geo.deadline.timeout_total must count only dials that
// were actually cut by the GEO hard deadline, not every connect timeout on a
// deadline-gated request. When the remaining budget exceeds the connect
// timeout, the dial is bounded by ConnectTimeout, so its expiry is an ordinary
// dial failure and must NOT be counted. When the remaining budget is smaller,
// dialContext narrows the dial budget to the deadline and its expiry IS a hard
// timeout cut and MUST be counted.
func TestGeoDialTimeoutCountingBoundToDeadlineBudget(t *testing.T) {
	cases := []struct {
		name           string
		hardTimeout    time.Duration
		connectTimeout time.Duration
		wantCount      uint64
	}{
		{"connect timeout beyond the budget is not a hard timeout", 8 * time.Second, 200 * time.Millisecond, 0},
		{"budget-narrowed dial cut is a hard timeout", 500 * time.Millisecond, 10 * time.Second, 1},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			r := require.New(t)

			// Failing dialer: records the dial timeout dialContext passed (so
			// the test can assert whether the budget was narrowed), sleeps a
			// fixed short interval, then fails with the same error shape a
			// connect timeout produces ("i/o timeout" wrapping
			// os.ErrDeadlineExceeded, which isGeoDeadlineTimeout reports as
			// true). Any counting decision must therefore come from whether the
			// budget was narrowed by the deadline, not from the error type.
			// The sleep is shorter than the budget so the proxy's 504 response
			// is written before the CONNECT client conn deadline fires.
			var dialMu sync.Mutex
			var dialTimeouts []time.Duration
			cfg := newGeoLiveGateConfig(t, "test-local-srv", tc.hardTimeout)
			r.NoError(cfg.SetAllowAddresses([]string{"127.0.0.1"}))
			cfg.ConnectTimeout = tc.connectTimeout
			cfg.ProxyDialTimeout = func(ctx context.Context, network, address string, timeout time.Duration) (net.Conn, error) {
				dialMu.Lock()
				dialTimeouts = append(dialTimeouts, timeout)
				dialMu.Unlock()
				time.Sleep(200 * time.Millisecond)
				return nil, &net.OpError{Op: "dial", Net: "tcp", Err: os.ErrDeadlineExceeded}
			}

			proxySrv := proxyServer(cfg)
			defer proxySrv.Close()

			// CONNECT request that must pass every gate (valid deadline, port
			// 443 allowed) and then fail in the dialer.
			start := time.Now()
			conn, err := net.Dial("tcp", hostOfURL(t, proxySrv.URL))
			r.NoError(err)
			defer conn.Close()
			req, err := http.NewRequest("CONNECT", "http://127.0.0.1:443", nil)
			r.NoError(err)
			req.Header.Set(GeoDeadlineHeaderName, geoLiveDeadlineHeader(t, start, 2*tc.hardTimeout))
			r.NoError(req.Write(conn))
			r.NoError(conn.SetDeadline(time.Now().Add(5 * time.Second)))
			br := bufio.NewReader(conn)
			resp, err := http.ReadResponse(br, req)
			r.NoError(err)
			resp.Body.Close()
			r.Equal(http.StatusGatewayTimeout, resp.StatusCode, "dial timeout must surface as 504, not a gate rejection")

			dialMu.Lock()
			r.Len(dialTimeouts, 1, "the failing dial must be the only one")
			dialTimeout := dialTimeouts[0]
			dialMu.Unlock()
			if tc.wantCount == 1 {
				assertDialTimeoutIsBoundedByDeadline(t, "dial timeout", dialTimeout, tc.hardTimeout)
			} else {
				r.Equal(tc.connectTimeout, dialTimeout, "dial must keep the un-narrowed ConnectTimeout when the budget is larger")
			}

			mc := cfg.MetricsClient.(*metrics.MockMetricsClient)
			count, err := mc.GetCount("geo.deadline.timeout_total", map[string]string{})
			if err != nil {
				// The mock errors on metrics that were never emitted; a
				// hard-timeout counter that was never emitted means zero cuts.
				r.Contains(err.Error(), "unknown metric", "GetCount failed for an unexpected reason")
				count = 0
			}
			r.Equal(tc.wantCount, count,
				"geo.deadline.timeout_total must count only dials cut by the narrowed hard-deadline budget")
		})
	}
}

// TestGeoConnectTunnelMidCutCounted pins the design §11 mid-tunnel counting: a
// CONNECT tunnel cut by the hard deadline mid-stream (both sides silent, idle
// reads must not refresh the budget) must increment geo.deadline.timeout_total
// exactly once, so the hard-timeout signal is observable on the main production
// path (HTTPS over CONNECT).
func TestGeoConnectTunnelMidCutCounted(t *testing.T) {
	const hardTimeout = time.Second
	r := require.New(t)

	targetLn, err := net.Listen("tcp", "127.0.0.1:0")
	r.NoError(err)
	defer targetLn.Close()
	targetDone := make(chan time.Time, 1)
	go func() {
		c, err := targetLn.Accept()
		if err != nil {
			return
		}
		defer c.Close()
		buf := make([]byte, 4096)
		if _, err := c.Read(buf); err != nil {
			targetDone <- time.Now()
		}
	}()

	cfg := newGeoLiveGateConfig(t, "test-local-srv", hardTimeout)
	r.NoError(cfg.SetAllowAddresses([]string{"127.0.0.1"}))
	_, portStr, err := net.SplitHostPort(targetLn.Addr().String())
	r.NoError(err)
	targetPort, err := strconv.Atoi(portStr)
	r.NoError(err)
	cfg.AllowedDestinationPorts[uint16(targetPort)] = struct{}{}

	proxySrv := proxyServer(cfg)
	defer proxySrv.Close()

	start := time.Now()
	tunnel, br := openConnectTunnel(t, hostOfURL(t, proxySrv.URL), targetLn.Addr().String(),
		geoLiveDeadlineHeader(t, start, 2*hardTimeout))
	defer tunnel.Close()

	// Both ends silent: the absolute deadlines fire at the hard deadline and
	// the proxy must cut the tunnel even though no bytes flowed.
	clientDone := make(chan time.Time, 1)
	go func() {
		buf := make([]byte, 4096)
		if _, err := br.Read(buf); err != nil {
			clientDone <- time.Now()
		}
	}()
	select {
	case at := <-clientDone:
		assertInDeadlineWindow(t, "client-side tunnel cut", at, start, hardTimeout)
	case <-time.After(6 * time.Second):
		t.Fatal("tunnel was not cut at the hard deadline (client side)")
	}
	select {
	case at := <-targetDone:
		assertInDeadlineWindow(t, "target-side tunnel cut", at, start, hardTimeout)
	case <-time.After(2 * time.Second):
		t.Fatal("target-side connection was not cut at the hard deadline")
	}

	// The cut must be observable as exactly one hard-timeout event.
	mc := cfg.MetricsClient.(*metrics.MockMetricsClient)
	require.Eventually(t, func() bool {
		count, err := mc.GetCount("geo.deadline.timeout_total", map[string]string{})
		return err == nil && count == 1
	}, 2*time.Second, 20*time.Millisecond, "mid-tunnel hard-deadline cut must be counted exactly once")
}

// TestGeoHardTimeoutMetricCounted pins the design §11 hard-timeout counter: a
// GEO deadline request whose trickling response body is cut at the hard
// deadline must increment geo.deadline.timeout_total.
func TestGeoHardTimeoutMetricCounted(t *testing.T) {
	const hardTimeout = time.Second
	r := require.New(t)

	upstreamClosed := make(chan time.Time, 1)
	trickle := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		w.WriteHeader(http.StatusOK)
		fl, ok := w.(http.Flusher)
		if !ok {
			return
		}
		buf := bytes.Repeat([]byte("x"), 128)
		for {
			if _, err := w.Write(buf); err != nil {
				upstreamClosed <- time.Now()
				return
			}
			fl.Flush()
			time.Sleep(100 * time.Millisecond)
		}
	}))
	defer trickle.Close()

	cfg := newGeoLiveGateConfig(t, "test-local-srv", hardTimeout)
	r.NoError(cfg.SetAllowAddresses([]string{"127.0.0.1"}))
	cfg.AllowedDestinationPorts[uint16(portOfURL(t, trickle.URL))] = struct{}{}
	cfg.DisableKeepAlives = true // the production gate requires this
	cfg.MaxConcurrentRequests = 1

	proxySrv := proxyServer(cfg)
	defer proxySrv.Close()
	client, err := proxyClient(proxySrv.URL)
	r.NoError(err)

	start := time.Now()
	req, err := http.NewRequest("GET", trickle.URL, nil)
	r.NoError(err)
	req.Header.Set(GeoDeadlineHeaderName, geoLiveDeadlineHeader(t, start, 2*hardTimeout))

	resp, err := client.Do(req)
	r.NoError(err)
	defer resp.Body.Close()
	r.Equal(http.StatusOK, resp.StatusCode)

	// Drain the trickling body; the proxy ends the response at the hard
	// deadline even though bytes keep flowing.
	readAtCh := make(chan time.Time, 1)
	go func() {
		_, _ = ioutil.ReadAll(resp.Body)
		readAtCh <- time.Now()
	}()
	select {
	case readAt := <-readAtCh:
		assertInDeadlineWindow(t, "body read end", readAt, start, hardTimeout)
	case <-time.After(4 * time.Second):
		trickle.CloseClientConnections()
		t.Fatal("trickling response body kept flowing past the hard deadline")
	}

	// The hard timeout event must be counted once the proxy cut the body at
	// the deadline.
	select {
	case <-upstreamClosed:
	case <-time.After(2 * time.Second):
		t.Fatal("upstream trickle connection was not closed at the hard deadline")
	}

	mc := cfg.MetricsClient.(*metrics.MockMetricsClient)
	count, err := mc.GetCount("geo.deadline.timeout_total", map[string]string{})
	r.NoError(err)
	// Exactly one hard-timeout cut per request: the dial and the header phase
	// completed, so only the body cut at the deadline may count, and it must
	// count once (single event, single count).
	r.Equal(uint64(1), count, "geo.deadline.timeout_total must count exactly one hard-timeout cut per request")
}

// TestTunnelsActiveGauge pins the design §11 current-CONNECT-tunnels gauge:
// TunnelLimiter emits tunnels.active on acquire and release.
func TestTunnelsActiveGauge(t *testing.T) {
	cfg := NewConfig()
	mc := metrics.NewMockMetricsClient()
	cfg.MetricsClient = mc
	limiter := NewTunnelLimiter(1, cfg)

	require.True(t, limiter.Acquire())
	require.False(t, limiter.Acquire(), "second tunnel must be rejected at capacity")

	values, err := mc.GetValues("tunnels.active", map[string]string{})
	require.NoError(t, err)
	require.Equal(t, []float64{1}, values, "gauge must report one active tunnel")

	limiter.Release()
	values, err = mc.GetValues("tunnels.active", map[string]string{})
	require.NoError(t, err)
	require.Equal(t, float64(0), values[len(values)-1], "gauge must report zero active tunnels after release")
}

// TestRequestsConcurrentGauge pins the design §11 current-HTTP-requests gauge:
// every request (not every tenth) updates requests.concurrent on enter and on
// exit.
func TestRequestsConcurrentGauge(t *testing.T) {
	cfg, err := testConfig("test-local-srv")
	require.NoError(t, err)
	require.NoError(t, cfg.SetAllowAddresses([]string{"127.0.0.1"}))
	cfg.MaxConcurrentRequests = 10

	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(200)
	}))
	defer backend.Close()

	handler := NewRateLimitedHandler(BuildProxy(cfg), cfg)
	server := httptest.NewServer(handler)
	defer server.Close()

	client, err := proxyClient(server.URL)
	require.NoError(t, err)
	for i := 0; i < 3; i++ {
		resp, err := client.Get(backend.URL)
		require.NoError(t, err)
		resp.Body.Close()
	}

	mc := cfg.MetricsClient.(*metrics.MockMetricsClient)
	values, err := mc.GetValues("requests.concurrent", map[string]string{})
	require.NoError(t, err)
	// Three sequential requests: one gauge update on enter, one on exit, per
	// request.
	require.Equal(t, 6, len(values))
	require.Equal(t, []float64{1, 0, 1, 0, 1, 0}, values)
}
