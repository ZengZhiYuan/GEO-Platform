package conntrack

import (
	"net"
	"sync/atomic"
	"testing"
	"time"

	cache "github.com/patrickmn/go-cache"
	"github.com/sirupsen/logrus"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"github.com/stripe/smokescreen/pkg/smokescreen/metrics"
)

var testLogger = logrus.New()

// TestConnTrackerDelete is a sanity check to ensure we aren't leaking
// connection references in the tracker's sync.Map
func TestConnTrackerDelete(t *testing.T) {
	tr := NewTestTracker(time.Second * 1)

	ic := tr.NewInstrumentedConn(&net.UnixConn{}, logrus.NewEntry(testLogger), "testDeleteConn", "localhost", "http", "test_project")
	ic.Close()

	tr.Range(func(k, v interface{}) bool {
		t.Fatal("conn map should be empty")
		return false
	})
}

// TestConnTrackerMaybeIdleIn tests that our `IdleIn` calculations are correct
func TestConnTrackerMaybeIdleIn(t *testing.T) {
	assert := assert.New(t)

	tr := NewTestTracker(time.Nanosecond)
	ic := tr.NewInstrumentedConn(&net.UnixConn{}, logrus.NewEntry(testLogger), "testMaybeIdle", "localhost", "http", "test_project")

	time.Sleep(time.Millisecond)

	// All connections should be idle
	assert.Zero(tr.MaybeIdleIn(time.Nanosecond))

	ic.Write([]byte("egress"))

	idleIn := tr.MaybeIdleIn(time.Second).Round(time.Second)
	assert.Equal(time.Second, idleIn)
}

func NewTestTracker(idle time.Duration) *Tracker {
	sd := atomic.Value{}
	sd.Store(false)

	return NewTracker(idle, metrics.NewNoOpMetricsClient(), logrus.New(), sd, nil)
}

// TestConnSuccessRateTracker tests that a ConnTracker with a ConnSuccessRateTracker correctly
// records connection attempts, calculates a success rate, and expires stored attempts.
func TestConnSuccessRateTracker(t *testing.T) {
	const calculationInterval = 10 * time.Millisecond

	type record struct {
		host    string
		success bool
	}

	var testCases = []struct {
		name          string
		additions     []record
		expireRecords bool
		expectedRate  float64
		totalConns    int
	}{
		{"fifty-percent-success", []record{{"foo.com", true}, {"bar.com", false}}, false, 50.0, 2},
		{"no-records", []record{}, false, 100.0, 0},
		// Expired records must be excluded from a report calculated after the window.
		{"expire-records", []record{{"foo.com", true}, {"bar.com", false}}, true, 100.0, 0},
		// Only the most recent record for a host is used in the computation
		{"dedup-hosts", []record{{"foo.com", false}, {"bar.com", false}, {"foo.com", true}}, false, 50.0, 2},
		// Our normalization scheme should resolve all of these to "foo.com"
		{"hostnames-normalized", []record{{"one.foo.com:443", false}, {"two.foo.com:80", false}, {"three.bar.foo.com", true}}, false, 100.0, 1},
	}

	for _, tc := range testCases {
		t.Run(tc.name, func(t *testing.T) {
			assert := assert.New(t)

			sd := atomic.Value{}
			sd.Store(false)
			mockMetricsClient := metrics.NewMockMetricsClient()
			// Rate and normalization checks must not race record expiration when CI is busy.
			calculationWindow := time.Duration(cache.NoExpiration)
			if tc.expireRecords {
				calculationWindow = 10 * time.Millisecond
			}
			tracker := NewTracker(
				time.Second,
				metrics.NewNoOpMetricsClient(), // We aren't testing metrics for the Tracker here, only for the embedded ConnSuccessRateTracker
				logrus.New(),
				sd,
				StartNewConnSuccessRateTracker(calculationInterval, calculationWindow, 0, mockMetricsClient))

			for _, record := range tc.additions {
				tracker.RecordAttempt(record.host, record.success)
			}

			// Require a new calculation, not the initial 100% / zero-connection value.
			reportAfter := time.Now()
			if tc.expireRecords {
				// Keep expired entries in the cache so this covers filtering, not janitor deletion.
				require.Equal(t, len(tc.additions), tracker.SuccessRateTracker.ConnAttempts.ItemCount())
				reportAfter = reportAfter.Add(calculationWindow)
			}
			require.Eventually(t, func() bool {
				stats := tracker.ReportConnectionSuccessRate()
				if !stats.CalculatedAt.After(reportAfter) || stats.ConnSuccessRate != tc.expectedRate || stats.TotalConns != tc.totalConns {
					return false
				}
				// Stats are stored before gauges are emitted; wait for both publications.
				rates, rateErr := mockMetricsClient.GetValues("cn.atpt.distinct_domains_success_rate", nil)
				counts, countErr := mockMetricsClient.GetValues("cn.atpt.distinct_domains", nil)
				return rateErr == nil && countErr == nil && len(rates) > 0 && len(counts) > 0 &&
					rates[len(rates)-1] == tc.expectedRate && counts[len(counts)-1] == float64(tc.totalConns)
			}, 5*time.Second, time.Millisecond, "waiting for a completed report: rate=%v, connections=%d", tc.expectedRate, tc.totalConns)

			stats := tracker.ReportConnectionSuccessRate()
			assert.InDelta(tc.expectedRate, stats.ConnSuccessRate, 0.01)
			assert.Equal(tc.totalConns, stats.TotalConns)

			v, err := mockMetricsClient.GetValues("cn.atpt.distinct_domains_success_rate", map[string]string{})
			assert.NoError(err)
			assert.Equal(tc.expectedRate, v[len(v)-1])

			v, err = mockMetricsClient.GetValues("cn.atpt.distinct_domains", map[string]string{})
			assert.NoError(err)
			assert.Equal(tc.totalConns, int(v[len(v)-1]))

		})
	}
}

func TestNoConnSuccessRateTracker(t *testing.T) {
	assert := assert.New(t)
	tracker := NewTestTracker(time.Second)

	assert.NotPanics(func() { tracker.RecordAttempt("foo.com", true) })
	stats := tracker.ReportConnectionSuccessRate()
	assert.Nil(stats)

}

func TestNormalizeDomainName(t *testing.T) {

	var testCases = []struct {
		domain     string
		normalized string
	}{
		{"34wfasdaskjgsf.hosting.company.com:443", "company.com"},
		{"foo.com", "foo.com"},
		{"bbc.co.uk:12345", "bbc.co.uk"},
		{"ab.cd.ef.co:000", "ef.co"},
		{"172.168.0.1:555", "172.168.0.1"},
		{"[2001:db8::1]:80", "2001:db8::1"},
	}

	for _, tc := range testCases {
		t.Run("normalize_test_"+tc.domain, func(t *testing.T) {
			assert.Equal(t, tc.normalized, normalizeDomainName(tc.domain))
		})
	}
}
