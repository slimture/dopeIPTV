//! Står i stället för ffmpeg, openssl och de andra facitprogrammen när testerna
//! körs under wine. Skickar allt vidare till `ombud.py`, som kör det riktiga.
use std::io::{Read, Write};
use std::net::TcpStream;

fn put(to: &mut impl Write, kind: u8, data: &[u8]) -> std::io::Result<()> {
    to.write_all(&[&[kind][..], &(data.len() as u32).to_le_bytes(), data].concat())
}

fn main() {
    let place = std::env::var("OMBUD").expect("OMBUD är inte satt");
    let (port, secret) = place.split_once(':').unwrap();
    let mut server = TcpStream::connect(("127.0.0.1", port.parse().unwrap())).expect("ombud.py är inte i gång");
    server.set_nodelay(true).unwrap();
    let program = std::env::current_exe().unwrap().file_stem().unwrap().to_str().unwrap().to_owned();
    let words: Vec<String> = [secret.to_owned(), program].into_iter().chain(std::env::args().skip(1)).collect();
    put(&mut server, 0, words.join("\0").as_bytes()).unwrap();
    let mut to = server.try_clone().unwrap();
    std::thread::spawn(move || {
        let mut data = vec![0; 1 << 16];
        while let Ok(count) = std::io::stdin().read(&mut data) {
            // En tom del betyder att inget mer kommer.
            if put(&mut to, 1, &data[..count]).is_err() || count == 0 {
                return;
            }
        }
        let _ = put(&mut to, 1, &[]);
    });
    loop {
        let mut head = [0; 5];
        server.read_exact(&mut head).unwrap();
        let mut data = vec![0; u32::from_le_bytes(head[1..].try_into().unwrap()) as usize];
        server.read_exact(&mut data).unwrap();
        // Slutar den som läser ska programmet märka det på samma sätt.
        let done = match head[0] {
            1 => std::io::stdout().write_all(&data).and_then(|()| std::io::stdout().flush()),
            2 => std::io::stderr().write_all(&data),
            _ => std::process::exit(data[0].into()),
        };
        if done.is_err() {
            std::process::exit(1);
        }
    }
}
