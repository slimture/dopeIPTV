//! What a channel has taught us, as a short text that the program can save for the next time. Never
//! an address.
const MOST_RESERVE: f64 = 10.0;
const MOST_QUIET: f64 = 60.0;
const MOST_CALM: f64 = 1e6;

#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Memory {
    /// How many seconds of reserve it needed.
    pub reserve: f64,
    /// How many bits per second the network managed, in HLS and DASH.
    pub speed: Option<u64>,
    /// How many seconds the server can be silent without anything being wrong.
    pub quiet: f64,
    /// How many seconds behind live we needed to be, and how long it has been calm since then.
    pub behind: f64,
    pub calm: f64,
}

impl std::fmt::Display for Memory {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        write!(f, "v1 reserve={:.2}", self.reserve)?;
        self.speed.map_or(Ok(()), |speed| write!(f, " speed={speed}"))?;
        if self.quiet > 0.0 {
            write!(f, " quiet={:.2}", self.quiet)?;
        }
        if self.behind > 0.0 { write!(f, " behind={:.2} calm={:.0}", self.behind, self.calm) } else { Ok(()) }
    }
}

impl std::str::FromStr for Memory {
    type Err = ();

    /// Unknown words are skipped, so that a later version can say more.
    fn from_str(text: &str) -> Result<Self, ()> {
        let mut words = text.split_whitespace();
        if words.next() != Some("v1") {
            return Err(());
        }
        let mut memory = Self::default();
        for (name, value) in words.filter_map(|w| w.split_once('=')) {
            match name {
                "reserve" => memory.reserve = value.parse().ok().filter(|r| (0.0..=MOST_RESERVE).contains(r)).ok_or(())?,
                "quiet" => memory.quiet = value.parse().ok().filter(|q| (0.0..=MOST_QUIET).contains(q)).ok_or(())?,
                "behind" => memory.behind = value.parse().ok().filter(|b| (0.0..=super::distance::MOST).contains(b)).ok_or(())?,
                "calm" => memory.calm = value.parse().ok().filter(|c| (0.0..=MOST_CALM).contains(c)).ok_or(())?,
                "speed" => memory.speed = Some(value.parse().map_err(|_| ())?),
                _ => {}
            }
        }
        Ok(memory)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fram_och_tillbaka() {
        for memory in [Memory { reserve: 1.25, speed: Some(5_000_000), quiet: 3.6, behind: 7.5, calm: 60.0 }, Memory { reserve: 0.2, ..Memory::default() }] {
            assert_eq!(memory.to_string().parse(), Ok(memory));
        }
        assert_eq!("v1 nytt=7 reserve=2 okänt".parse(), Ok(Memory { reserve: 2.0, ..Memory::default() }));
        for wrong in ["", "v2 reserve=1", "v1 reserve=x", "v1 reserve=NaN", "v1 reserve=-1", "v1 reserve=1e9", "v1 speed=-3", "v1 quiet=99", "v1 behind=31", "v1 calm=-1"] {
            assert_eq!(wrong.parse::<Memory>(), Err(()), "{wrong}");
        }
    }
}
