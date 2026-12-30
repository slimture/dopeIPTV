//! MPEG-TS: the tables, the clock and the packets.
use super::Unit;
use super::container::{Container, Format};
use super::shape::Shape;
use super::timeline::{SECOND, WRAP};
use crate::audio::decoder::can_play;
use crate::demux::{Track, ts_write::{Head, TsWriter}};

/// The first picture gets this time in the file, so that the clock fits before it.
const BASE: i64 = SECOND * 7 / 5;
/// The clock lies this far before what is to be decoded.
const CLOCK: i64 = SECOND * 7 / 10;
/// The tables come at least this often, for whoever starts reading in the middle.
const TABLES: i64 = SECOND / 2;

pub struct TsFile {
    writer: TsWriter,
    /// Is it picture, is it text, and does the track remain?
    streams: Vec<(bool, bool, bool)>,
    tables: Option<i64>,
    clock: i64,
}

impl Default for TsFile {
    fn default() -> Self {
        Self { writer: TsWriter::new(Vec::new()), streams: Vec::new(), tables: None, clock: 0 }
    }
}

impl Container for TsFile {
    fn add(&mut self, track: &Track) -> usize {
        let (kind, about) = Shape::new(track, Format::Ts).map(|s| s.stream).unwrap_or_default();
        self.tables = None;
        self.streams.push((track.codec.is_video(), !track.codec.is_video() && !can_play(track.codec), true));
        let at = self.writer.add(kind, about);
        let carries = self.streams.iter().rposition(|s| s.0 && s.2).or(self.streams.iter().position(|s| !s.1));
        self.writer.set_clock(carries.unwrap_or(0));
        at
    }

    /// The track keeps its number, so that whoever plays it continues.
    fn describe(&mut self, stream: usize, track: &Track) {
        let sound = can_play(track.codec);
        if (sound || track.codec.is_video()) && let Ok(shape) = Shape::new(track, Format::Ts) {
            self.streams[stream].2 = true;
            if self.writer.change(stream, shape.stream.0, shape.stream.1) {
                self.tables = None;
            }
        }
    }

    fn remove(&mut self, stream: usize) {
        self.streams[stream].2 = false;
        self.writer.remove(stream);
        self.tables = None;
    }

    fn write(&mut self, stream: usize, unit: Unit, out: &mut Vec<u8>) {
        if self.tables.is_none_or(|t| unit.order - t >= TABLES) || unit.key {
            self.writer.tables(out);
            self.tables = Some(unit.order);
        }
        let place = |time: i64| (time + BASE).max(0);
        self.clock = self.clock.max(place(unit.order - CLOCK));
        let stamp = |time: i64| (place(time) % WRAP) as u64;
        let head = Head {
            pts: unit.pts.map(stamp),
            dts: unit.pts.filter(|&pts| self.streams[stream].0 && unit.order < pts).map(|_| stamp(unit.order)),
            clock: (self.writer.clock() == stream).then_some(self.clock as u64),
            key: unit.key,
        };
        self.writer.write(stream, head, &unit.data, out);
    }
}
