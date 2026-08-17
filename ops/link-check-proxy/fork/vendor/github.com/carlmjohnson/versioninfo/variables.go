// Package versioninfo uses runtime.ReadBuildInfo() to set global executable revision information if possible.
package versioninfo

import "time"

var (
	// Version will be the version tag if the binary is built with "go install url/tool@version".
	// If the binary is built some other way, it will be "(devel)".
	Version = "unknown"
	// Revision is taken from the vcs.revision tag in Go 1.18+.
	Revision = "unknown"
	// LastCommit is taken from the vcs.time tag in Go 1.18+.
	LastCommit time.Time
	// DirtyBuild is taken from the vcs.modified tag in Go 1.18+.
	//
	// Fork deviation (Task 9 fix round 1, see PATCHES.md): default flipped
	// true -> false. Upstream defaults true so binaries built without VCS
	// metadata are conservatively marked dirty; our supply-chain builds are
	// always container builds whose context has no .git, so the upstream
	// default made every build report an unconditional, meaningless "-dirty".
	// With this default, builds carrying real vcs.modified=true metadata
	// still report "-dirty" (modern.go init() overrides the default), so dev
	// builds stay truthful. The -X linker flag cannot override a bool
	// variable ("cannot set with -X: not a var of type string"), hence the
	// source-level default.
	DirtyBuild = false
)
