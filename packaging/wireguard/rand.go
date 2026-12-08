package main

import "crypto/rand"

// randReader is where keys come from: the system's own random source.
var randReader = rand.Reader
