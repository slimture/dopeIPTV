//! Encryption that the host program handles, through the header file. The program in C does it with
//! OpenSSL in memory, in the same way as SSLEngine on Android.
use super::common::{Temp, ffmpeg, library};
use super::tls::{Certificates, SServer};
use std::process::Command;

const PROGRAM: &str = r#"
#include "dopeplayer.h"
#include <assert.h>
#include <openssl/err.h>
#include <openssl/ssl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

typedef struct { SSL_CTX *ctx; SSL *ssl; BIO *in, *out; } session;
static int opened, closed;

static void *open_session(void *user, const char *host, int32_t verify, const char *ca_file) {
    assert(user == &opened);
    session *s = calloc(1, sizeof *s);
    opened++;
    s->ctx = SSL_CTX_new(TLS_client_method());
    if (ca_file) SSL_CTX_load_verify_locations(s->ctx, ca_file, NULL);
    else SSL_CTX_set_default_verify_paths(s->ctx);
    SSL_CTX_set_verify(s->ctx, verify ? SSL_VERIFY_PEER : SSL_VERIFY_NONE, NULL);
    s->ssl = SSL_new(s->ctx);
    SSL_set1_host(s->ssl, host);
    SSL_set_tlsext_host_name(s->ssl, host);
    s->in = BIO_new(BIO_s_mem());
    s->out = BIO_new(BIO_s_mem());
    BIO_set_mem_eof_return(s->in, -1);
    SSL_set_bio(s->ssl, s->in, s->out);
    SSL_set_connect_state(s->ssl);
    return s;
}

static int32_t next(session *s, int result) {
    int error = result > 0 ? SSL_ERROR_NONE : SSL_get_error(s->ssl, result);
    if (error == SSL_ERROR_ZERO_RETURN) return DOPE_TLS_CLOSED;
    if (error != SSL_ERROR_NONE && error != SSL_ERROR_WANT_READ) return DOPE_TLS_FAILED;
    if (BIO_pending(s->out)) return DOPE_TLS_WRITE;
    return SSL_is_init_finished(s->ssl) ? DOPE_TLS_READY : DOPE_TLS_READ;
}

static int32_t wrap(void *p, const uint8_t *data, size_t size, size_t *taken, uint8_t *out, size_t room, size_t *made) {
    session *s = p;
    int result = 1;
    assert(room >= 65536);
    *taken = 0;
    if (!SSL_is_init_finished(s->ssl)) result = SSL_do_handshake(s->ssl);
    else if (size) {
        result = SSL_write(s->ssl, data, size > 16384 ? 16384 : (int)size);
        if (result > 0) *taken = result;
    }
    int count = BIO_read(s->out, out, (int)room);
    *made = count > 0 ? count : 0;
    return next(s, result);
}

static int32_t unwrap(void *p, const uint8_t *data, size_t size, size_t *taken, uint8_t *out, size_t room, size_t *made) {
    session *s = p;
    int result;
    *taken = *made = 0;
    if (size < 5 || size < 5u + (data[3] << 8 | data[4])) return DOPE_TLS_READ;
    *taken = 5 + (data[3] << 8 | data[4]);
    BIO_write(s->in, data, (int)*taken);
    if (!SSL_is_init_finished(s->ssl)) result = SSL_do_handshake(s->ssl);
    else {
        result = SSL_read(s->ssl, out, (int)room);
        if (result > 0) *made = result;
    }
    return next(s, result);
}

static size_t reason(void *p, char *text, size_t size) {
    long verified = SSL_get_verify_result(((session *)p)->ssl);
    return snprintf(text, size, "programmet säger: %s", X509_verify_cert_error_string(verified));
}

static void close_session(void *p) {
    session *s = p;
    closed++;
    SSL_free(s->ssl);
    SSL_CTX_free(s->ctx);
    free(s);
}

int main(int argc, char **argv) {
    (void)argc;
    dope_tls tls = {&opened, open_session, wrap, unwrap, reason, close_session}, broken = tls;
    dope_player *p = dope_new("finnsinte");
    dope_frame f;
    char text[300] = "";
    int wait, shown = 0;
    broken.close = NULL;
    assert(dope_set_tls(p, &broken) == -1 && dope_set_tls(NULL, &tls) == -1);
    assert(dope_set_tls(p, &tls) == 0 && dope_set(p, "tls-ca-file", argv[2]) == 0 && dope_open(p, argv[1]) == 0);
    for (int n = 0; n < 500 && shown < 20 && !strstr(text, "säger"); n++) {
        shown += dope_next_frame(p, &f, &wait);
        usleep(wait * 1000);
        dope_error(p, text, sizeof text);
    }
    dope_stop(p);
    assert(opened > 0 && opened == closed);
    assert(dope_set_tls(p, NULL) == 0);
    dope_free(p);
    printf("%d bilder, %s\n", shown, text);
    return 0;
}
"#;

#[test]
fn programmet_skoter_krypteringen() {
    let certificates = Certificates::new("vard");
    certificates.issue("dator", "DNS:localhost", &[]);
    let source = Temp::with("vard.c", PROGRAM.as_bytes());
    let (program, library) = (Temp::new("prov-vard"), library());
    let include = concat!(env!("CARGO_MANIFEST_DIR"), "/include");
    let built = Command::new("cc")
        .args(["-std=c11", "-D_DEFAULT_SOURCE", "-Wall", "-Wextra", "-Werror", "-Wno-deprecated-declarations", "-I", include, "-o", &program.0, &source.0])
        .arg(&library)
        .args(["-lssl", "-lcrypto"])
        .status()
        .unwrap();
    assert!(built.success());
    let run = |port: u16, ca: &str| {
        let output = Command::new(&program.0)
            .args([&format!("https://localhost:{port}/"), ca])
            .env("LD_LIBRARY_PATH", library.parent().unwrap())
            .output()
            .unwrap();
        String::from_utf8_lossy(&[output.stdout, output.stderr].concat()).into_owned()
    };
    let ca = certificates.path("ca.pem");
    let picture = ["-f", "lavfi", "-i", "testsrc2=s=640x480:r=25", "-t", "2", "-c:v", "mpeg2video", "-b:v", "8M", "-f", "mpegts"];
    let film = ffmpeg(&picture, &[]);
    for version in ["-tls1_3", "-tls1_2"] {
        let mut server = SServer::new(&certificates, "dator", &[version]);
        let port = server.port;
        let text = std::thread::scope(|scope| {
            let running = scope.spawn(|| run(port, &ca));
            server.answer(&[format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", film.len()).as_bytes(), &film].concat());
            running.join().unwrap()
        });
        assert!(text.starts_with("20 bilder"), "{version}: {text}");
    }
    // The program's no applies, and is visible.
    let other = Certificates::new("vard-annan");
    let server = SServer::new(&certificates, "dator", &[]);
    let text = run(server.port, &other.path("ca.pem"));
    println!("{}", text.trim());
    assert!(text.starts_with("0 bilder") && text.contains("programmet säger: "), "{text}");
}
