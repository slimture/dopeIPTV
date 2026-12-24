// dopeiptv-wg: WireGuard for dopeIPTV's home server, in user space
// (docs/design/remote-access.md, section 8).
//
// wireguard-go with its user-space network stack: no tunnel device, no
// root, no system setting changed. The app starts it with no arguments and
// speaks to it in JSON lines - everything secret on its standard input,
// never in its arguments - and it answers on its standard output. It ends
// when its input closes.
//
// Inside the tunnel the server has one address and listens there on the
// ports the app names, nothing else: no routing, no other address, no way
// from the tunnel to the home network or the internet. Each connection is
// handed to the app over loopback, to a door of its own, after one line -
// "DPTWG1 <the run's secret> <the peer's address in the tunnel>\n" - so the
// app counts it as that device, never as this computer.
package main

import (
	"bufio"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/netip"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/crypto/curve25519"
	"golang.zx2c4.com/wireguard/conn"
	"golang.zx2c4.com/wireguard/device"
	"golang.zx2c4.com/wireguard/ipc"
	"golang.zx2c4.com/wireguard/tun/netstack"
)

const (
	// MTU inside the tunnel: WireGuard's usual, room for IPv6 outside.
	mtu = 1420
	// At most so many peers, forwarded ports, connections handed on at once.
	maxPeers       = 64
	maxForwards    = 4
	maxConnections = 256
	// A line of input at most.
	maxLine = 64 * 1024
	// How long the app's door may take to answer a connection.
	dialTimeout = 5 * time.Second
	// The door line's own word, and a secret's length in hex.
	doorWord     = "DPTWG1"
	secretHexLen = 32
)

var hexSecret = regexp.MustCompile(`^[0-9a-f]{32,128}$`)

type peer struct {
	Public  string `json:"public"`
	Address string `json:"address"`
}

type forward struct {
	Port int    `json:"port"`
	To   string `json:"to"`
}

type request struct {
	Op       string    `json:"op"`
	Private  string    `json:"private,omitempty"`
	Port     int       `json:"port,omitempty"`
	Address  string    `json:"address,omitempty"`
	Peers    []peer    `json:"peers,omitempty"`
	Forwards []forward `json:"forwards,omitempty"`
	Secret   string    `json:"secret,omitempty"`
}

type tunnel struct {
	dev       *device.Device
	net       *netstack.Net
	addr      netip.Addr
	prefix    netip.Prefix
	listeners []net.Listener
	slots     chan struct{}
	secret    string
	port      int
}

var out = json.NewEncoder(os.Stdout)
var outLock sync.Mutex

func say(v map[string]any) {
	outLock.Lock()
	defer outLock.Unlock()
	_ = out.Encode(v)
}

func fail(op string, err error) {
	say(map[string]any{"op": "error", "for": op, "why": err.Error()})
}

// key32 reads a WireGuard key: 32 bytes in standard base64.
func key32(text string) ([]byte, error) {
	raw, err := base64.StdEncoding.Strict().DecodeString(text)
	if err != nil || len(raw) != 32 {
		return nil, errors.New("not a key")
	}
	return raw, nil
}

func publicOf(private []byte) ([]byte, error) {
	return curve25519.X25519(private, curve25519.Basepoint)
}

func genkey() (map[string]any, error) {
	var private [32]byte
	if _, err := io.ReadFull(randReader, private[:]); err != nil {
		return nil, err
	}
	// RFC 7748's clamping, as wg genkey does.
	private[0] &= 248
	private[31] = (private[31] & 127) | 64
	public, err := publicOf(private[:])
	if err != nil {
		return nil, err
	}
	return map[string]any{"op": "key", "private": base64.StdEncoding.EncodeToString(private[:]),
		"public": base64.StdEncoding.EncodeToString(public)}, nil
}

// peersConfig is wireguard-go's configuration text for *peers*: every one
// inside *prefix*, its address alone (/32 or /128) routed to it.
func peersConfig(peers []peer, prefix netip.Prefix, server netip.Addr) (string, error) {
	if len(peers) > maxPeers {
		return "", errors.New("too many peers")
	}
	var b strings.Builder
	seenKey := map[string]bool{}
	seenAddr := map[netip.Addr]bool{}
	for _, p := range peers {
		key, err := key32(p.Public)
		if err != nil {
			return "", fmt.Errorf("a peer's key: %w", err)
		}
		addr, err := netip.ParseAddr(p.Address)
		if err != nil || !prefix.Contains(addr) || addr == server || addr == prefix.Addr() {
			return "", errors.New("a peer's address is not one of the tunnel's")
		}
		if seenKey[p.Public] || seenAddr[addr] {
			return "", errors.New("a peer twice")
		}
		seenKey[p.Public], seenAddr[addr] = true, true
		fmt.Fprintf(&b, "public_key=%s\nreplace_allowed_ips=true\nallowed_ip=%s/%d\n",
			hex.EncodeToString(key), addr, addr.BitLen())
	}
	return b.String(), nil
}

// errPortInUse is up's one answer for a UDP port another program holds,
// whichever step found it and whatever the system calls it - the app then
// picks another the first time (services/wg_keeper.py).
var errPortInUse = errors.New("port in use")

func portInUse(err error) bool {
	var ipcErr *device.IPCError
	if errors.As(err, &ipcErr) && ipcErr.ErrorCode() == ipc.IpcErrorPortInUse {
		return true
	}
	return errors.Is(err, syscall.EADDRINUSE) || errors.Is(err, errnoInUse)
}

// listenPort is the UDP port the device really listens on, 0 for none.
func listenPort(dev *device.Device) int {
	text, err := dev.IpcGet()
	if err != nil {
		return 0
	}
	for _, line := range strings.Split(text, "\n") {
		if v, ok := strings.CutPrefix(line, "listen_port="); ok {
			port, _ := strconv.Atoi(v)
			return port
		}
	}
	return 0
}

func up(r request) (*tunnel, error) {
	private, err := key32(r.Private)
	if err != nil {
		return nil, fmt.Errorf("the private key: %w", err)
	}
	if r.Port < 1024 || r.Port > 65535 {
		return nil, errors.New("not a port")
	}
	prefix, err := netip.ParsePrefix(r.Address)
	if err != nil || !prefix.Addr().Is4() || prefix.Bits() < 16 || prefix.Bits() > 30 ||
		!prefix.Addr().IsPrivate() {
		return nil, errors.New("the tunnel's address is a private IPv4 network, /16 to /30")
	}
	server := prefix.Addr()
	prefix = prefix.Masked()
	if server == prefix.Addr() {
		return nil, errors.New("the server's address is the network's own")
	}
	if !hexSecret.MatchString(r.Secret) || len(r.Secret) < secretHexLen {
		return nil, errors.New("not a secret")
	}
	if len(r.Forwards) == 0 || len(r.Forwards) > maxForwards {
		return nil, errors.New("one to four ports are forwarded")
	}
	for _, f := range r.Forwards {
		host, port, err := net.SplitHostPort(f.To)
		if err != nil || (host != "127.0.0.1" && host != "::1") || f.Port < 1 || f.Port > 65535 {
			return nil, errors.New("a door is a port on this computer's loopback")
		}
		if n, err := strconv.Atoi(port); err != nil || n < 1 || n > 65535 {
			return nil, errors.New("not a door's port")
		}
	}
	peers, err := peersConfig(r.Peers, prefix, server)
	if err != nil {
		return nil, err
	}
	tdev, tnet, err := netstack.CreateNetTUN([]netip.Addr{server}, nil, mtu)
	if err != nil {
		return nil, fmt.Errorf("the network stack: %w", err)
	}
	logger := device.NewLogger(device.LogLevelSilent, "")
	dev := device.NewDevice(tdev, conn.NewDefaultBind(), logger)
	config := fmt.Sprintf("private_key=%s\nlisten_port=%d\n", hex.EncodeToString(private), r.Port) + peers
	if err := dev.IpcSet(config); err != nil {
		dev.Close()
		if portInUse(err) {
			return nil, errPortInUse
		}
		return nil, fmt.Errorf("the configuration: %w", err)
	}
	if err := dev.Up(); err != nil {
		dev.Close()
		if portInUse(err) {
			return nil, errPortInUse
		}
		return nil, fmt.Errorf("the port: %w", err)
	}
	// wireguard-go brings the device up from a goroutine of its own too. One
	// that failed on a held port has forgotten the port, and Up then takes any
	// free one without a word.
	if got := listenPort(dev); got != r.Port {
		dev.Close()
		return nil, errPortInUse
	}
	t := &tunnel{dev: dev, net: tnet, addr: server, prefix: prefix,
		slots: make(chan struct{}, maxConnections), secret: r.Secret, port: r.Port}
	for _, f := range r.Forwards {
		l, err := tnet.ListenTCP(&net.TCPAddr{IP: server.AsSlice(), Port: f.Port})
		if err != nil {
			t.close()
			return nil, fmt.Errorf("listening in the tunnel: %w", err)
		}
		t.listeners = append(t.listeners, l)
		go t.serve(l, f.To)
	}
	return t, nil
}

func (t *tunnel) close() {
	for _, l := range t.listeners {
		_ = l.Close()
	}
	t.dev.Close()
}

func (t *tunnel) serve(l net.Listener, door string) {
	for {
		c, err := l.Accept()
		if err != nil {
			return
		}
		select {
		case t.slots <- struct{}{}:
			go func() {
				defer func() { <-t.slots }()
				t.hand(c, door)
			}()
		default:
			_ = c.Close()
		}
	}
}

// hand passes connection *c* from the tunnel to the app's *door*, after the
// door's line naming the peer.
func (t *tunnel) hand(c net.Conn, door string) {
	defer c.Close()
	from, err := netip.ParseAddrPort(c.RemoteAddr().String())
	if err != nil || !t.prefix.Contains(from.Addr().Unmap()) {
		return
	}
	d, err := net.DialTimeout("tcp", door, dialTimeout)
	if err != nil {
		return
	}
	defer d.Close()
	if _, err := fmt.Fprintf(d, "%s %s %s\n", doorWord, t.secret, from.Addr().Unmap()); err != nil {
		return
	}
	done := make(chan struct{}, 2)
	pipe := func(dst, src net.Conn) {
		_, _ = io.Copy(dst, src)
		if tc, ok := dst.(interface{ CloseWrite() error }); ok {
			_ = tc.CloseWrite()
		}
		done <- struct{}{}
	}
	go pipe(d, c)
	go pipe(c, d)
	<-done
	<-done
}

// setPeers lets exactly *peers* in: those gone taken out, those new or moved
// to another address written - and one that stays as it is not touched, for
// replacing it would end its session and stall what it plays until its
// WireGuard shakes hands again.
func (t *tunnel) setPeers(peers []peer) error {
	if _, err := peersConfig(peers, t.prefix, t.addr); err != nil {
		return err
	}
	now, err := t.addresses()
	if err != nil {
		return err
	}
	var b strings.Builder
	var changed []peer
	for _, p := range peers {
		if at, ok := now[p.Public]; !ok || at != p.Address {
			changed = append(changed, p)
		}
		delete(now, p.Public)
	}
	for public := range now {
		key, err := key32(public)
		if err != nil {
			return err
		}
		fmt.Fprintf(&b, "public_key=%s\nremove=true\n", hex.EncodeToString(key))
	}
	config, err := peersConfig(changed, t.prefix, t.addr)
	if err != nil {
		return err
	}
	return t.dev.IpcSet(b.String() + config)
}

// addresses are the peers let in now and each one's address, from
// wireguard-go's own ("" for one with none).
func (t *tunnel) addresses() (map[string]string, error) {
	text, err := t.dev.IpcGet()
	if err != nil {
		return nil, err
	}
	out := map[string]string{}
	public := ""
	for _, line := range strings.Split(text, "\n") {
		k, v, _ := strings.Cut(line, "=")
		switch k {
		case "public_key":
			raw, err := hex.DecodeString(v)
			if err != nil {
				return nil, err
			}
			public = base64.StdEncoding.EncodeToString(raw)
			out[public] = ""
		case "allowed_ip":
			out[public] = strings.TrimSuffix(v, "/32")
		}
	}
	return out, nil
}

// stats are each peer's last handshake and bytes, from wireguard-go's own.
func (t *tunnel) stats() ([]map[string]any, error) {
	text, err := t.dev.IpcGet()
	if err != nil {
		return nil, err
	}
	var peers []map[string]any
	var cur map[string]any
	for _, line := range strings.Split(text, "\n") {
		k, v, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		switch k {
		case "public_key":
			raw, err := hex.DecodeString(v)
			if err != nil {
				cur = nil
				continue
			}
			cur = map[string]any{"public": base64.StdEncoding.EncodeToString(raw)}
			peers = append(peers, cur)
		case "last_handshake_time_sec", "rx_bytes", "tx_bytes":
			if cur != nil {
				n, _ := strconv.ParseInt(v, 10, 64)
				cur[map[string]string{"last_handshake_time_sec": "handshake", "rx_bytes": "rx",
					"tx_bytes": "tx"}[k]] = n
			}
		}
	}
	return peers, nil
}

func main() {
	if len(os.Args) > 1 {
		fmt.Fprintln(os.Stderr, "dopeiptv-wg takes no arguments: it is driven on its input by dopeIPTV")
		os.Exit(2)
	}
	in := bufio.NewScanner(os.Stdin)
	in.Buffer(make([]byte, 4096), maxLine)
	var t *tunnel
	for in.Scan() {
		var r request
		if err := json.Unmarshal(in.Bytes(), &r); err != nil {
			fail("", errors.New("not a request"))
			continue
		}
		switch r.Op {
		case "genkey":
			got, err := genkey()
			if err != nil {
				fail(r.Op, err)
				continue
			}
			say(got)
		case "public":
			private, err := key32(r.Private)
			if err == nil {
				var public []byte
				if public, err = publicOf(private); err == nil {
					say(map[string]any{"op": "public", "public": base64.StdEncoding.EncodeToString(public)})
					continue
				}
			}
			fail(r.Op, errors.New("not a key"))
		case "up":
			if t != nil {
				fail(r.Op, errors.New("up already"))
				continue
			}
			got, err := up(r)
			if err != nil {
				fail(r.Op, err)
				continue
			}
			t = got
			say(map[string]any{"op": "up", "port": t.port})
		case "peers":
			if t == nil {
				fail(r.Op, errors.New("not up"))
				continue
			}
			if err := t.setPeers(r.Peers); err != nil {
				fail(r.Op, err)
				continue
			}
			say(map[string]any{"op": "peers", "count": len(r.Peers)})
		case "stats":
			if t == nil {
				fail(r.Op, errors.New("not up"))
				continue
			}
			got, err := t.stats()
			if err != nil {
				fail(r.Op, err)
				continue
			}
			say(map[string]any{"op": "stats", "peers": got})
		default:
			fail(r.Op, errors.New("no such op"))
		}
	}
	if t != nil {
		t.close()
	}
}
