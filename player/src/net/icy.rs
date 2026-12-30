//! The titles in web radio. The server puts them in the middle of the audio, at regular intervals
//! that it states in `icy-metaint`: one byte with the length in units of 16, and then the text.

pub struct Icy {
    every: usize,
    /// How much audio is left until the next text.
    sound: usize,
    /// The text on its way, and how long it will be.
    text: Vec<u8>,
    wanted: usize,
    /// What came after a title waits until the title has been fetched, so that it
    /// ends up in the right place in the audio.
    title: Option<String>,
    rest: Vec<u8>,
}

impl Icy {
    pub fn new(every: usize) -> Self {
        Self { every, sound: every, text: Vec::new(), wanted: 0, title: None, rest: Vec::new() }
    }

    /// A title that applies from the audio that comes now.
    pub fn title(&mut self) -> Option<String> {
        self.title.take()
    }

    /// What has already arrived, as much as fits.
    pub fn waiting(&mut self, out: &mut [u8]) -> usize {
        let count = out.len().min(self.rest.len());
        out[..count].copy_from_slice(&self.rest[..count]);
        self.rest.drain(..count);
        count
    }

    /// Leaves only the audio in `data`, up to the next title, and says how much it is.
    pub fn strip(&mut self, data: &mut [u8]) -> usize {
        let (mut from, mut to) = (0, 0);
        while from < data.len() {
            let left = data.len() - from;
            if self.wanted > 0 {
                let count = left.min(self.wanted - self.text.len());
                self.text.extend_from_slice(&data[from..from + count]);
                from += count;
                if self.text.len() == self.wanted {
                    self.title = parse(&self.text);
                    self.text.clear();
                    (self.wanted, self.sound) = (0, self.every);
                    if self.title.is_some() {
                        self.rest.splice(0..0, data[from..].iter().copied());
                        break;
                    }
                }
            } else if self.sound == 0 {
                self.wanted = usize::from(data[from]) * 16;
                from += 1;
                if self.wanted == 0 {
                    self.sound = self.every;
                }
            } else {
                let count = left.min(self.sound);
                data.copy_within(from..from + count, to);
                self.sound -= count;
                (from, to) = (from + count, to + count);
            }
        }
        to
    }
}

/// `StreamTitle='Artist - Song';StreamUrl='...';`. An apostrophe can be part of the title.
fn parse(data: &[u8]) -> Option<String> {
    let text = match std::str::from_utf8(data) {
        Ok(text) => text.into(),
        Err(_) => data.iter().map(|&b| char::from(b)).collect::<String>(),
    };
    let (_, rest) = text.split_once("StreamTitle='")?;
    let end = rest.find("';").or_else(|| rest.rfind('\''))?;
    Some(rest[..end].trim().into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn titlarna_plockas_ut_hur_det_an_delas() {
        let sound: Vec<u8> = (0..100_000u32).map(|n| (n * 7 % 251) as u8).collect();
        let titles = ["StreamTitle='Åsa - Don't stop';StreamUrl='';", "", "StreamTitle='';"];
        let mut stream = Vec::new();
        for (n, part) in sound.chunks(8192).enumerate() {
            stream.extend_from_slice(part);
            if part.len() == 8192 {
                let text = titles[n % 3].as_bytes();
                stream.push(text.len().div_ceil(16) as u8);
                stream.extend_from_slice(text);
                stream.resize(stream.len() + text.len().next_multiple_of(16) - text.len(), 0);
            }
        }
        for size in [1, 2, 15, 1000, 8192, 8193, 200_000] {
            let (mut icy, mut out, mut seen) = (Icy::new(8192), Vec::new(), Vec::new());
            for part in stream.chunks(size) {
                let mut part = part.to_vec();
                loop {
                    let count = icy.strip(&mut part);
                    out.extend_from_slice(&part[..count]);
                    let Some(title) = icy.title() else { break };
                    assert_eq!(out.len() % 8192, 0, "titeln kommer där den låg");
                    seen.push(title);
                    part = vec![0; 200_100];
                    let count = icy.waiting(&mut part);
                    part.truncate(count);
                }
            }
            assert!(out == sound, "{size}");
            assert_eq!((seen.len(), &*seen[0], &*seen[1]), (8, "Åsa - Don't stop", ""), "{size}");
        }
        assert_eq!(parse(b"StreamTitle='H\xe4st'").as_deref(), Some("Häst"));
    }
}
