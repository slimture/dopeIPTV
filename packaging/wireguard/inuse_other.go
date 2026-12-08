//go:build !windows

package main

import "syscall"

// errnoInUse: the system's own EADDRINUSE (inuse_windows.go for Windows).
const errnoInUse = syscall.EADDRINUSE
