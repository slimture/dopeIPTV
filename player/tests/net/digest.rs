//! Digest login (RFC 7616) against a server in Python, which works out everything itself.
use super::common::Temp;
use super::hls::openssl;
use super::server::{Server, respond};
use super::{everything, hasty, packets};
use dopeplayer::net::{Cause, Feed, Options};
use std::io::{BufRead, BufReader, Write};
use std::net::TcpStream;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// Arguments: the method, how many requests a nonce is good for, and the folder with the files.
const SERVER: &str = r#"
import hashlib, os, re, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
way, uses, folder = sys.argv[1], int(sys.argv[2]), sys.argv[3]
H = lambda t: (hashlib.sha256 if 'SHA' in way else hashlib.md5)(t.encode()).hexdigest()
nonces = {}
class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def judge(self):
        line = self.headers.get('Authorization', '')
        if not line.startswith('Digest '):
            return line.split(' ')[0] or 'inget'
        v = {m[0]: m[1] or m[2] for m in re.findall(r'(\w+)=(?:"([^"]*)"|([^, ]*))', line)}
        if v['uri'] != self.path or v['opaque'] != 'o/1' or v['algorithm'] != way:
            return 'konstig'
        name = H('jag:ett, hem') if way == 'SHA-256' else 'jag'
        ours = H('jag:ett, hem:p@ss:ord')
        if 'sess' in way:
            ours = H(f"{ours}:{v['nonce']}:{v['cnonce']}")
        right = H(f"{ours}:{v['nonce']}:{v['nc']}:{v['cnonce']}:auth:{H('GET:' + self.path)}")
        if v['username'] != name or v['response'] != right:
            return 'fel'
        last = nonces.get(v['nonce'])
        if last is None or last >= uses:
            return 'gammal'
        if int(v['nc'], 16) != last + 1:
            return 'omspelad'
        nonces[v['nonce']] = last + 1
        return 'ok'
    def do_GET(self):
        verdict = 'fram' if self.path.startswith('/hit') else self.judge()
        # The whole line at once, because several threads write.
        sys.stdout.write(f'{self.path} {verdict}\n')
        sys.stdout.flush()
        if verdict == 'fram':
            self.send_response(204)
            self.end_headers()
            return
        if verdict != 'ok':
            fresh = os.urandom(8).hex()
            nonces[fresh] = 0
            self.send_response(401)
            more = ', userhash=true' if way == 'SHA-256' else ''
            stale = ', stale=true' if verdict == 'gammal' else ''
            self.send_header('WWW-Authenticate', f'Digest realm="ett, hem", nonce="{fresh}", opaque="o/1", algorithm={way}, qop="auth-int, auth"{more}{stale}, Basic realm="x"')
            self.send_header('Content-Length', '4')
            self.end_headers()
            self.wfile.write(b'nej\n')
            return
        if self.path.startswith('/start'):
            self.send_response(302)
            self.send_header('Location', f'http://127.0.0.1:{self.server.server_port}/lista.m3u8?a=b,c')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        data = open(folder + '/' + self.path.split('?')[0].strip('/'), 'rb').read().replace(b'PORT', str(self.server.server_port).encode())
        self.send_response(200)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def log_message(self, *a): pass
server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
print(server.server_port, flush=True)
server.serve_forever()
"#;

struct Guard {
    child: Child,
    port: u16,
    log: Arc<Mutex<Vec<String>>>,
}

impl Guard {
    fn new(way: &str, uses: usize, folder: &str) -> Self {
        let mut child = Command::new("python3").args(["-c", SERVER, way, &uses.to_string(), folder]).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().unwrap();
        let mut lines = BufReader::new(child.stdout.take().unwrap()).lines().map_while(Result::ok);
        let port = lines.next().unwrap().parse().unwrap();
        let log = Arc::new(Mutex::new(Vec::new()));
        let copy = log.clone();
        std::thread::spawn(move || lines.for_each(|l| copy.lock().unwrap().push(l)));
        Self { child, port, log }
    }

    /// The server writes the line before the response, but it may still be on its way through the pipe. A
    /// request of our own ends up after all the others: when that line has arrived they have too.
    fn settle(&self) {
        static NUMBER: AtomicUsize = AtomicUsize::new(0);
        let mark = format!("/hit{}", NUMBER.fetch_add(1, Ordering::Relaxed));
        let mut stream = TcpStream::connect(("127.0.0.1", self.port)).unwrap();
        write!(stream, "GET {mark} HTTP/1.0\r\n\r\n").unwrap();
        let begun = Instant::now();
        while !self.log.lock().unwrap().iter().any(|l| *l == format!("{mark} fram")) {
            assert!(begun.elapsed() < Duration::from_secs(20), "servern svarar inte");
            std::thread::sleep(Duration::from_millis(2));
        }
    }

    fn count(&self, verdict: &str) -> usize {
        self.settle();
        self.log.lock().unwrap().iter().filter(|l| l.ends_with(&format!(" {verdict}"))).count()
    }
}

impl Drop for Guard {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[test]
fn lista_nyckel_bitar_och_omdirigering_med_digest() {
    // The last segment is with someone else, who must not be told anything.
    let whole = packets(400);
    let parts: Vec<Vec<u8>> = whole.chunks(100 * 188).map(<[u8]>::to_vec).collect();
    let far = openssl("-e", &format!("{:032x}", 3), &parts[3]);
    let other = Server::new(move |_, s| respond(s, "200 OK", "", &far));
    let folder = Temp::new("digest");
    std::fs::create_dir_all(&folder.0).unwrap();
    let write = |name: &str, data: &[u8]| std::fs::write(format!("{}/{name}", folder.0), data).unwrap();
    (0..3).for_each(|n| write(&format!("{n}.ts"), &openssl("-e", &format!("{n:032x}"), &parts[n])));
    write("nyckel", super::hls::KEY);
    let far = other.url("/3.ts");
    write("lista.m3u8", format!("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-KEY:METHOD=AES-128,URI=\"http://127.0.0.1:PORT/nyckel\"\n#EXTINF:4,\n0.ts\n#EXTINF:4,\nhttp://127.0.0.1:PORT/1.ts\n#EXTINF:4,\n/2.ts?x=\"1\n#EXTINF:4,\n{far}\n#EXT-X-ENDLIST\n").as_bytes());

    for (way, uses) in [("MD5", 100), ("SHA-256", 100), ("MD5-sess", 100), ("SHA-256-sess", 2), ("MD5", 1)] {
        let guard = Guard::new(way, uses, &folder.0);
        // The requests are counted, so none may be repeated because Python is slow.
        let patient = Duration::from_secs(20);
        let options = Options { headers: vec![("Cookie".into(), "kaka=1".into())], connect_timeout: patient, response_timeout: patient, silence: patient, ..hasty() };
        let address = |login: &str| format!("http://{login}@127.0.0.1:{}/start", guard.port);
        let mut feed = Feed::new(&address("jag:p%40ss:ord"), options.clone()).unwrap();
        let (data, _) = everything(&mut feed).unwrap();
        println!("{way}, {uses} frågor per nonce: {} rätt, {} för gamla, {} bara Basic", guard.count("ok"), guard.count("gammal"), guard.count("Basic"));
        assert!(data == whole, "{way}");
        // The password in clear text once, before we know better.
        assert_eq!((guard.count("Basic"), guard.count("fel") + guard.count("konstig") + guard.count("omspelad") + guard.count("inget")), (1, 0));
        assert_eq!(guard.count("gammal"), (guard.count("ok") - 1) / uses);

        // Wrong password: two attempts. The second first tries the nonce there is, which may be too old.
        let error = everything(&mut Feed::new(&address("jag:fel"), Options { waits: 0.0, ..options }).unwrap()).unwrap_err();
        assert_eq!((error.cause(), guard.count("fel")), (Cause::Login, 3), "{:?}", guard.log.lock().unwrap());
        assert!(!error.to_string().contains("jag"));
    }
    assert!(other.requests().len() == 5 && other.requests().iter().all(|r| !r.head.contains("Authorization") && !r.head.contains("Cookie")));
    std::fs::remove_dir_all(&folder.0).unwrap();
}
