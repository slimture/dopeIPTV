package main

import "syscall"

// errnoInUse is Winsock's WSAEADDRINUSE: Go's syscall.EADDRINUSE on Windows
// is a number of its own that no socket call returns.
const errnoInUse = syscall.Errno(10048)
