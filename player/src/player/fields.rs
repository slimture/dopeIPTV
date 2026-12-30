//! Turns interlaced pictures into whole ones, two from each, on the way from the decoder.
use crate::video::Picture;
use crate::video::deinterlace::{Around, Deinterlacer, Stocks};
use std::sync::Arc;

#[derive(Clone)]
pub struct Shot {
    pub time: i64,
    pub length: i64,
    pub picture: Arc<Picture>,
}

/// Which pictures should be made whole.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Deinterlace {
    No,
    /// Those that the stream says are interlaced.
    #[default]
    Auto,
    /// All: some broadcasters say the wrong thing.
    Always,
}

/// The deinterlacing needs the picture before and the picture after.
#[derive(Default)]
pub struct Fields {
    before: Option<Shot>,
    /// Waits for the picture after.
    held: Option<Shot>,
    /// The memory from pictures that have been shown.
    stocks: Stocks,
}

/// The adjacent one, if it really is adjacent and is of the same kind.
fn near<'a>(this: &'a Shot, other: Option<&'a Shot>) -> &'a Picture {
    let fits = |other: &&Shot| {
        let (a, b) = (&this.picture, &other.picture);
        (this.time - other.time).abs() <= this.length.max(other.length) * 3 / 2
            && a.format == b.format
    };
    &other.filter(fits).unwrap_or(this).picture
}

impl Fields {
    pub fn push(&mut self, mut shot: Shot, wanted: Deinterlace, out: &mut Vec<Shot>) {
        self.release(Some(&shot), out);
        // A stream that only claims to have whole pictures says nothing about the rows. Top row first is the
        // usual in everything except DV.
        if wanted == Deinterlace::Always && shot.picture.format.progressive && !shot.picture.top_first {
            shot.picture = Arc::new(Picture { top_first: true, ..Picture::clone(&shot.picture) });
        }
        if wanted == Deinterlace::No || wanted == Deinterlace::Auto && shot.picture.progressive {
            self.before = Some(shot.clone());
            out.push(shot);
        } else if self.before.is_none() {
            // The first one does not wait for the next: the channel change must be fast.
            self.held = Some(shot);
            self.release(None, out);
        } else {
            self.held = Some(shot);
        }
    }

    /// Hands out the one that is waiting.
    pub fn finish(&mut self, out: &mut Vec<Shot>) {
        self.release(None, out);
        self.before = None;
    }

    fn release(&mut self, after: Option<&Shot>, out: &mut Vec<Shot>) {
        let Some(this) = self.held.take() else { return };
        let picture = &this.picture;
        let around = Around { before: near(&this, self.before.as_ref()), this: picture, after: near(&this, after) };
        let deinterlacer = Deinterlacer::reusing(around, &self.stocks);
        let field = this.length / if picture.repeat_first { 3 } else { 2 };
        for second in [false, true] {
            let mut whole = Picture::clone(picture);
            whole.pixels = deinterlacer.picture(second);
            let (time, length) = if second { (this.time + field, this.length - field) } else { (this.time, field) };
            (whole.progressive, whole.repeat_first, whole.pts) = (true, false, Some(time as u64));
            out.push(Shot { time, length, picture: Arc::new(whole) });
        }
        self.before = Some(this);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::{Kind, Plane, VideoFormat};

    const LENGTH: i64 = 3600;

    /// The top rows have one value and the bottom ones another.
    fn shot(n: i64, progressive: bool, top_first: bool, repeat_first: bool) -> Shot {
        let plane = |w: usize, h: usize| {
            let row = |y: usize| vec![(n * 20) as u8 + if (y % 2 == 0) == top_first { 0 } else { 10 }; w];
            Plane { data: (0..h).flat_map(row).collect(), stride: w }
        };
        let format = VideoFormat { width: 32, height: 32, progressive, ..VideoFormat::default() };
        let planes = [plane(32, 32), plane(16, 16), plane(16, 16)];
        let picture = Picture { format, kind: Kind::I, pixels: planes.into(), pts: None, progressive, top_first, repeat_first, damaged: false, dolby: None };
        Shot { time: n * LENGTH, length: LENGTH, picture: Arc::new(picture) }
    }

    fn times(out: &[Shot]) -> Vec<i64> {
        out.iter().map(|s| s.time).collect()
    }

    #[test]
    fn tva_bilder_av_varje_och_forsta_genast() {
        for top_first in [true, false] {
            let (mut fields, mut out) = (Fields::default(), Vec::new());
            fields.push(shot(0, false, top_first, false), Deinterlace::Auto, &mut out);
            assert_eq!(times(&out), [0, 1800], "väntar inte på nästa");
            fields.push(shot(1, false, top_first, false), Deinterlace::Auto, &mut out);
            assert_eq!(out.len(), 2);
            fields.push(shot(2, false, top_first, false), Deinterlace::Auto, &mut out);
            fields.finish(&mut out);
            assert_eq!(times(&out), [0, 1800, 3600, 5400, 7200, 9000]);
            assert!(out.iter().all(|s| s.picture.progressive && s.picture.pts == Some(s.time as u64)));
            // The field that is shown keeps its rows: the right order in time.
            let own = |s: &Shot, second: bool| s.picture.bytes(0).0[32 * (16 + usize::from(top_first == second))];
            assert_eq!([own(&out[2], false), own(&out[3], true), own(&out[4], false), own(&out[5], true)], [20, 30, 40, 50]);
        }
    }

    #[test]
    fn hela_bilder_gar_rakt_igenom() {
        let (mut fields, mut out) = (Fields::default(), Vec::new());
        fields.push(shot(0, true, true, false), Deinterlace::Auto, &mut out);
        fields.push(shot(1, false, true, false), Deinterlace::Auto, &mut out);
        fields.push(shot(2, true, true, false), Deinterlace::Auto, &mut out);
        assert_eq!(times(&out), [0, 3600, 5400, 7200]);
        // Turned off in the middle: the one that is waiting comes first.
        fields.push(shot(3, false, true, false), Deinterlace::Auto, &mut out);
        fields.push(shot(4, false, true, false), Deinterlace::No, &mut out);
        assert_eq!(times(&out)[4..], [10800, 12600, 14400]);
        assert!(!out[6].picture.progressive);
    }

    #[test]
    fn alltid_aven_nar_strommen_sager_hela() {
        let (mut fields, mut out) = (Fields::default(), Vec::new());
        // The whole stream claims to be progressive, so the order of the rows is not known.
        for n in 0..3 {
            fields.push(shot(n, true, n == 1, false), Deinterlace::Always, &mut out);
        }
        fields.finish(&mut out);
        assert_eq!(times(&out), [0, 1800, 3600, 5400, 7200, 9000]);
        assert!(out.iter().all(|s| s.picture.top_first && s.picture.progressive));
        // If only the picture says so, what it says about the rows applies.
        let mut mixed = shot(3, false, false, false);
        mixed.picture = Arc::new(Picture { progressive: true, ..Picture::clone(&mixed.picture) });
        out.clear();
        fields.push(mixed.clone(), Deinterlace::Always, &mut out);
        fields.finish(&mut out);
        assert!(out.len() == 2 && !out[0].picture.top_first);
        out.clear();
        fields.push(mixed, Deinterlace::Auto, &mut out);
        assert_eq!(out.len(), 1);
    }

    #[test]
    fn upprepad_halvbild_och_hal() {
        let (mut fields, mut out) = (Fields::default(), Vec::new());
        fields.push(shot(0, false, true, true), Deinterlace::Auto, &mut out);
        assert_eq!(times(&out), [0, 1200]);
        // Neighbors on the other side of a gap, or of another size, are not used.
        let (a, b) = (shot(1, false, true, false), shot(50, false, true, false));
        assert!(std::ptr::eq(near(&a, Some(&b)), &*a.picture));
        let c = shot(2, false, true, false);
        assert!(std::ptr::eq(near(&a, Some(&c)), &*c.picture));
    }
}
