package main

import (
	"context"
	"log"
	"net/http"
	"os"

	"github.com/sirupsen/logrus"
	"github.com/stripe/smokescreen/cmd"
	"github.com/stripe/smokescreen/pkg/smokescreen"
)

// This default implementation of RoleFromRequest uses the CommonName of the
// client's certificate.  If no certificate is provided, the AllowMissingRole
// configuration option will control whether the request is rejected, or the
// default ACL is applied.
func defaultRoleFromRequest(req *http.Request) (string, error) {
	if req.TLS == nil {
		return "", smokescreen.MissingRoleError("defaultRoleFromRequest requires TLS")
	}
	if len(req.TLS.PeerCertificates) == 0 {
		return "", smokescreen.MissingRoleError("client did not provide certificate")
	}
	return req.TLS.PeerCertificates[0].Subject.CommonName, nil
}

func main() {
	// Subcommand dispatch happens before any configuration is parsed so the
	// healthcheck probe never depends on proxy config (brief Step 3). The
	// existing --help/--version handling of the main binary is unaffected.
	if len(os.Args) > 1 && os.Args[1] == "healthcheck" {
		if err := cmd.HealthcheckCommand(os.Args[2:]); err != nil {
			logrus.Fatalf("healthcheck failed: %v", err)
		}
		return
	}

	conf, err := cmd.NewConfiguration(nil, nil)
	if err != nil {
		logrus.Fatalf("Could not create configuration: %v", err)
	} else if conf != nil {
		conf.RoleFromRequest = defaultRoleFromRequest

		conf.Log.Formatter = &logrus.JSONFormatter{}

		adapter := &smokescreen.Log2LogrusWriter{
			Entry: conf.Log.WithField("stdlog", "1"),
		}

		// Set the standard logger to use our logger's writer as output.
		log.SetOutput(adapter)
		log.SetFlags(0)

		// Production fail-fast (design §7.2/§9/§11): configuration and keys
		// are validated BEFORE any proxy or health listener starts.
		if err := conf.Validate(); err != nil {
			conf.Log.Fatalf("invalid configuration: %v", err)
		}

		// The health endpoint starts on the loopback interface before the
		// proxy listener.
		health, err := smokescreen.StartHealthServer(conf)
		if err != nil {
			conf.Log.Fatalf("failed to start health server: %v", err)
		}
		// A fatal health condition (config corruption, unreadable keys, or a
		// failed health listener) exits the process non-zero so the container
		// restart policy restarts it.
		go func() {
			if err := <-health.Err(); err != nil {
				conf.Log.Fatalf("fatal health condition: %v", err)
			}
		}()

		smokescreen.StartWithConfig(conf, nil)

		// Graceful shutdown of the health server once the proxy exits.
		ctx, cancel := context.WithTimeout(context.Background(), smokescreen.HealthShutdownTimeout)
		defer cancel()
		if err := health.Shutdown(ctx); err != nil {
			conf.Log.WithError(err).Warn("health server shutdown failed")
		}
	}
	// Otherwise, --help or --version was passed and handled by NewConfiguration, so do nothing
}
