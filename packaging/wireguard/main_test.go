package main

import (
	"bufio"
	"context"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"strings"
	"testing"
	"time"

	"golang.zx2c4.com/wireguard/conn"
	"golang.zx2c4.com/wireguard/device"
	"golang.zx2c4.com/wireguard/tun/netstack"
)

func mustKey(t *testing.T) (string, string) {
	t.Helper()
	k, err := genkey()
	if err != nil {
		t.Fatal(err)
	}
	return k["private"].(string), k["public"].(string)
}

func hexOf(t *testing.T, b64 string) string {
	raw, err := key32(b64)
	if err != nil {
		t.Fatal(err)
	}
	return hex.EncodeToString(raw)
}

func freeUDP(t *testing.T) int {
	c, err := net.ListenPacket("udp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	return c.LocalAddr().(*net.UDPAddr).Port + 0
}

// client is a device in the tunnel: its own wireguard-go and network stack.
func client(t *testing.T, private, serverPublic string, addr string, port int) *netstack.Net {
	t.Helper()
	tdev, tnet, err := netstack.CreateNetTUN([]netip.Addr{netip.MustParseAddr(addr)}, nil, mtu)
	if err != nil {
		t.Fatal(err)
	}
	dev := device.NewDevice(tdev, conn.NewDefaultBind(), device.NewLogger(device.LogLevelSilent, ""))
	t.Cleanup(dev.Close)
	cfg := fmt.Sprintf("private_key=%s\npublic_key=%s\nendpoint=127.0.0.1:%d\nallowed_ip=10.77.5.1/32\n"+
		"persistent_keepalive_interval=1\n", hexOf(t, private), hexOf(t, serverPublic), port)
	if err := dev.IpcSet(cfg); err != nil {
		t.Fatal(err)
	}
	if err := dev.Up(); err != nil {
		t.Fatal(err)
	}
	return tnet
}

func TestAPeerReachesTheDoorNamedAndNothingElse(t *testing.T) {
	door, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer door.Close()
	lines := make(chan string, 4)
	go func() {
		for {
			c, err := door.Accept()
			if err != nil {
				return
			}
			go func(c net.Conn) {
				defer c.Close()
				r := bufio.NewReader(c)
				line, _ := r.ReadString('\n')
				lines <- strings.TrimSpace(line)
				got, _ := r.ReadString('\n')
				fmt.Fprintf(c, "echo %s", got)
			}(c)
		}
	}()
	sPriv, sPub := mustKey(t)
	cPriv, cPub := mustKey(t)
	_, otherPub := mustKey(t)
	port := freeUDP(t)
	secret := strings.Repeat("ab", 16)
	tun, err := up(request{Op: "up", Private: sPriv, Port: port, Address: "10.77.5.1/24", Secret: secret,
		Peers:    []peer{{Public: cPub, Address: "10.77.5.2"}, {Public: otherPub, Address: "10.77.5.3"}},
		Forwards: []forward{{Port: 3676, To: door.Addr().String()}}})
	if err != nil {
		t.Fatal(err)
	}
	defer tun.close()
	tnet := client(t, cPriv, sPub, "10.77.5.2", port)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	c, err := tnet.DialContext(ctx, "tcp", "10.77.5.1:3676")
	if err != nil {
		t.Fatal(err)
	}
	fmt.Fprint(c, "hello\n")
	buf := make([]byte, 64)
	c.SetReadDeadline(time.Now().Add(5 * time.Second))
	n, _ := c.Read(buf)
	if string(buf[:n]) != "echo hello\n" {
		t.Fatalf("through the tunnel: %q", buf[:n])
	}
	c.Close()
	if got := <-lines; got != "DPTWG1 "+secret+" 10.77.5.2" {
		t.Fatalf("the door's line: %q", got)
	}
	ctx2, cancel2 := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel2()
	if c2, err := tnet.DialContext(ctx2, "tcp", "10.77.5.1:22"); err == nil {
		c2.Close()
		t.Fatal("a port not forwarded answered")
	}
	stats, err := tun.stats()
	if err != nil || len(stats) != 2 {
		t.Fatalf("stats: %v %v", stats, err)
	}
	if err := tun.setPeers([]peer{{Public: otherPub, Address: "10.77.5.3"}}); err != nil {
		t.Fatal(err)
	}
	ctx3, cancel3 := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel3()
	if c3, err := tnet.DialContext(ctx3, "tcp", "10.77.5.1:3676"); err == nil {
		c3.SetReadDeadline(time.Now().Add(2 * time.Second))
		fmt.Fprint(c3, "x\n")
		if n, _ := c3.Read(buf); n > 0 {
			t.Fatal("a removed peer still reached the door")
		}
		c3.Close()
	}
}

func TestWhatUpRefuses(t *testing.T) {
	priv, pub := mustKey(t)
	ok := request{Op: "up", Private: priv, Port: 51820, Address: "10.77.5.1/24",
		Secret: strings.Repeat("ab", 16), Forwards: []forward{{Port: 3676, To: "127.0.0.1:9"}}}
	bad := []func(r *request){
		func(r *request) { r.Private = "x" },
		func(r *request) { r.Port = 80 },
		func(r *request) { r.Address = "8.8.8.1/24" },
		func(r *request) { r.Address = "10.77.5.0/24" },
		func(r *request) { r.Address = "10.0.0.1/8" },
		func(r *request) { r.Secret = "short" },
		func(r *request) { r.Forwards = []forward{{Port: 3676, To: "192.168.1.5:80"}} },
		func(r *request) { r.Forwards = nil },
		func(r *request) { r.Peers = []peer{{Public: pub, Address: "10.77.6.2"}} },
		func(r *request) { r.Peers = []peer{{Public: pub, Address: "10.77.5.1"}} },
		func(r *request) {
			r.Peers = []peer{{Public: pub, Address: "10.77.5.2"}, {Public: pub, Address: "10.77.5.3"}}
		},
	}
	for i, change := range bad {
		r := ok
		change(&r)
		if tun, err := up(r); err == nil {
			tun.close()
			t.Fatalf("case %d was taken", i)
		}
	}
}

func TestAKeyIsWhatWgMakes(t *testing.T) {
	priv, pub := mustKey(t)
	raw, _ := base64.StdEncoding.DecodeString(priv)
	if raw[0]&7 != 0 || raw[31]&128 != 0 || raw[31]&64 == 0 {
		t.Fatal("not clamped")
	}
	p, _ := key32(priv)
	again, _ := publicOf(p)
	if base64.StdEncoding.EncodeToString(again) != pub {
		t.Fatal("the public key is not the private key's")
	}
}

func TestAPortAnotherProgramHoldsIsSaidSo(t *testing.T) {
	priv, _ := mustKey(t)
	held, err := net.ListenUDP("udp4", &net.UDPAddr{Port: 0})
	if err != nil {
		t.Fatal(err)
	}
	defer held.Close()
	port := held.LocalAddr().(*net.UDPAddr).Port
	if port < 1024 {
		t.Skip("a low port")
	}
	// Many times: wireguard-go's own goroutine races up for the port.
	for i := 0; i < 300; i++ {
		_, err = up(request{Op: "up", Private: priv, Port: port, Address: "10.77.5.1/24",
			Secret: strings.Repeat("ab", 16), Forwards: []forward{{Port: 8443, To: "127.0.0.1:1"}}})
		if !errors.Is(err, errPortInUse) {
			t.Fatalf("a held port: %v", err)
		}
	}
}
