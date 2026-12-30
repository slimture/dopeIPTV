//! Sounds to encode, made here: music, speech, hits, tones and noise. Two channels at 48 kHz.
use std::f32::consts::TAU;

pub const RATE: u32 = 48_000;

struct Noise(u32);

impl Noise {
    /// Between -1 and 1.
    fn next(&mut self) -> f32 {
        self.0 = self.0.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        (self.0 >> 8) as f32 / (1 << 23) as f32 - 1.0
    }
}

struct Room {
    sides: [Vec<f32>; 2],
    noise: Noise,
}

impl Room {
    fn new(seconds: f32) -> Self {
        let empty = vec![0.0; (seconds * RATE as f32) as usize];
        Self { sides: [empty.clone(), empty], noise: Noise(7) }
    }

    /// Adds a sound. `place` is from 0 at the left to 1 at the right.
    fn add(&mut self, at: f32, place: f32, sound: impl IntoIterator<Item = f32>) {
        let from = (at * RATE as f32) as usize;
        let [left, right] = [(1.0 - place).sqrt(), place.sqrt()];
        for (n, value) in sound.into_iter().enumerate() {
            let Some(l) = self.sides[0].get_mut(from + n) else { return };
            *l += left * value;
            self.sides[1][from + n] += right * value;
        }
    }

    /// A plucked string (Karplus and Strong).
    fn string(&mut self, hz: f32, seconds: f32) -> Vec<f32> {
        let size = (RATE as f32 / hz) as usize;
        let mut ring: Vec<f32> = (0..size).map(|_| 0.3 * self.noise.next()).collect();
        (0..(seconds * RATE as f32) as usize).map(|n| {
            let (a, b) = (ring[n % size], ring[(n + 1) % size]);
            ring[n % size] = 0.498 * (a + b);
            a
        }).collect()
    }

    /// A hit with noise that dies away in this many seconds.
    fn hit(&mut self, loud: f32, fade: f32, hz: f32) -> Vec<f32> {
        (0..(fade * 8.0 * RATE as f32) as usize).map(|n| {
            let t = n as f32 / RATE as f32;
            loud * (-t / fade).exp() * (0.6 * self.noise.next() + 0.4 * (TAU * hz * t).sin())
        }).collect()
    }

    fn finish(self) -> Vec<f32> {
        let most = self.sides.iter().flatten().fold(0.0f32, |m, v| m.max(v.abs()));
        self.sides[0].iter().zip(&self.sides[1]).flat_map(|(l, r)| [l * 0.8 / most, r * 0.8 / most]).collect()
    }
}

/// Chords on strings, bass and drums.
pub fn music(seconds: f32) -> Vec<f32> {
    let mut room = Room::new(seconds);
    let chords = [[196.0, 246.9, 293.7, 392.0], [174.6, 220.0, 261.6, 349.2], [164.8, 207.7, 246.9, 329.6], [146.8, 185.0, 220.0, 293.7]];
    for beat in 0..(seconds * 4.0) as usize {
        let at = beat as f32 / 4.0;
        let chord = chords[beat / 8 % 4];
        let string = room.string(chord[beat % 4] * if beat % 3 == 0 { 2.0 } else { 1.0 }, 1.5);
        room.add(at, 0.2 + 0.2 * (beat % 4) as f32, string);
        if beat.is_multiple_of(2) {
            let bass = room.string(chord[0] / 4.0, 0.8).into_iter().map(|v| 1.2 * v);
            room.add(at, 0.5, bass);
        }
        let drum = match beat % 4 {
            0 => room.hit(0.5, 0.05, 60.0),
            2 => room.hit(0.4, 0.03, 190.0),
            _ => room.hit(0.12, 0.015, 9000.0),
        };
        room.add(at, 0.55, drum);
    }
    room.finish()
}

/// A voice: the pulses of the vocal cords through three resonances, with s sounds between the words.
pub fn speech(seconds: f32) -> Vec<f32> {
    let mut room = Room::new(seconds);
    let count = (seconds * RATE as f32) as usize;
    let (mut out, mut phase) = (Vec::with_capacity(count), 0.0);
    let mut state = [[0.0f32; 2]; 3];
    for n in 0..count {
        let t = n as f32 / RATE as f32;
        let hz = 110.0 + 25.0 * (TAU * 0.7 * t).sin();
        phase += hz / RATE as f32;
        let mut pulse = 0.02 * room.noise.next();
        if phase >= 1.0 {
            phase -= 1.0;
            pulse += 1.0;
        }
        let word = (TAU * 1.5 * t).sin().max(0.0).sqrt();
        let vowel = (t * 3.0) as usize % 3;
        let places = [[700.0, 1200.0, 2600.0], [300.0, 2200.0, 3000.0], [450.0, 850.0, 2500.0]][vowel];
        let mut voice = 0.0;
        for (s, hz) in state.iter_mut().zip(places) {
            let r = 0.985f32;
            let new = pulse + 2.0 * r * (TAU * hz / RATE as f32).cos() * s[0] - r * r * s[1];
            *s = [new, s[0]];
            voice += new;
        }
        let hiss = if (TAU * 1.5 * t).sin() < -0.6 { 0.6 * room.noise.next() } else { 0.0 };
        out.push(word * voice + hiss);
    }
    room.add(0.0, 0.5, out);
    room.finish()
}

/// Castanets: short hits in almost total silence.
pub fn hits(seconds: f32) -> Vec<f32> {
    let mut room = Room::new(seconds);
    for n in 0..(seconds * 5.0) as usize {
        let hit = room.hit(0.7, 0.004, 2400.0);
        room.add(0.107 + n as f32 * 0.2 + 0.0131 * (n % 7) as f32, 0.3 + 0.1 * (n % 5) as f32, hit);
    }
    let quiet: Vec<f32> = (0..(seconds * RATE as f32) as usize).map(|_| 1e-4 * room.noise.next()).collect();
    room.add(0.0, 0.5, quiet);
    room.finish()
}

/// Pure tones that ring for a long time, like a glockenspiel.
pub fn tones(seconds: f32) -> Vec<f32> {
    let mut room = Room::new(seconds);
    for n in 0..(seconds * 3.0) as usize {
        let hz = 523.25 * 2f32.powf([0, 4, 7, 11, 12, 16, 19][n % 7] as f32 / 12.0);
        let bell = move |n: usize| {
            let t = n as f32 / RATE as f32;
            [(1.0, 1.0), (2.76, 0.5), (5.4, 0.25)].iter().map(|(f, a)| a * (TAU * hz * f * t).sin()).sum::<f32>() * (-1.5 * t).exp()
        };
        room.add(n as f32 / 3.0, 0.2 + 0.1 * (n % 7) as f32, (0..2 * RATE as usize).map(bell));
    }
    room.finish()
}

/// The cheers of an audience: noise that differs between the channels and swells.
pub fn crowd(seconds: f32) -> Vec<f32> {
    let mut noise = Noise(3);
    let mut low = [0.0f32; 2];
    (0..(seconds * RATE as f32) as usize).flat_map(|n| {
        let loud = 0.3 + 0.2 * (TAU * 0.9 * n as f32 / RATE as f32).sin();
        low = low.map(|l| 0.6 * l + 0.4 * noise.next());
        low.map(|l| loud * l)
    }).collect()
}
