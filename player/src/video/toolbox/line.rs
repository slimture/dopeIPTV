//! The queue of pictures waiting for an answer. It makes sure the answers come in order,
//! and decides what an error means.
use super::surface::Buffer;
use super::{Answer, DROPPED, Fault, Shape, Surface, judge};
use crate::video::{Pixels, Plane};
use std::collections::VecDeque;
use std::sync::{Arc, Mutex, MutexGuard};

/// This many pictures in a row may fail before software takes over.
const PATIENCE: u32 = 50;
/// This many starting points in a row.
const STARTS: u32 = 2;

struct Waiting {
    number: usize,
    shape: Shape,
    start: bool,
    /// Expected to fail, and no other picture needs it.
    leading: bool,
    hidden: bool,
    direct: bool,
    answer: Answer,
    result: Option<Result<Pixels, i32>>,
}

#[derive(Default)]
struct State {
    next: usize,
    /// Applies to the pictures queued from now on.
    direct: bool,
    waiting: VecDeque<Waiting>,
    /// Some thread is handing out answers right now.
    busy: bool,
    fault: Option<Fault>,
    /// Something went wrong since `take_hurt`.
    hurt: bool,
    /// Errors since the last whole picture, all of them and those at starting points.
    wrong: u32,
    starts: u32,
    /// Handed out in place of a picture that could not be decoded.
    last: Option<(Shape, Pixels)>,
}

#[derive(Default)]
pub struct Line(Mutex<State>);

impl Line {
    fn state(&self) -> MutexGuard<'_, State> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn fault(&self) -> Option<Fault> {
        self.state().fault.clone()
    }

    /// The pictures from now on may be drawn without passing through the computer's memory.
    pub fn set_direct(&self, on: bool) {
        self.state().direct = on;
    }

    pub fn take_hurt(&self) -> bool {
        std::mem::take(&mut self.state().hurt)
    }

    /// Queues the picture and returns its number.
    pub fn push(&self, answer: Answer, shape: Shape, start: bool, leading: bool, hidden: bool) -> usize {
        let mut state = self.state();
        state.next += 1;
        let number = state.next;
        let direct = state.direct;
        state.waiting.push_back(Waiting { number, shape, start, leading, hidden, direct, answer, result: None });
        number
    }

    pub fn heard<B: Buffer>(&self, number: usize, result: Result<B, i32>) {
        let mut state = self.state();
        let Some(at) = state.waiting.iter().position(|w| w.number == number) else { return };
        let result = result.map(|buffer| {
            let mut surface = Surface::new(buffer, state.waiting[at].shape)?;
            surface.direct = state.waiting[at].direct;
            Some(surface)
        });
        state.waiting[at].result = match result {
            Ok(Some(surface)) => Some(Ok(Pixels::Card { owner: Arc::new(surface), at: (0, 0) })),
            Ok(None) => {
                state.fault.get_or_insert(Fault::Never("VideoToolbox gave a picture of the wrong size".into()));
                None
            }
            // The stream can ask for it later, and then it must exist.
            Err(DROPPED) if state.waiting[at].hidden => {
                state.fault.get_or_insert(Fault::Never("VideoToolbox does not hand out hidden pictures".into()));
                None
            }
            Err(code) => Some(Err(code)),
        };
        self.settle(state);
    }

    /// Hands out what is finished, without the lock: whoever gets the answer may need
    /// other locks.
    fn settle<'a>(&'a self, mut state: MutexGuard<'a, State>) {
        if std::mem::replace(&mut state.busy, true) {
            return;
        }
        while state.fault.is_some() || state.waiting.front().is_some_and(|w| w.result.is_some()) {
            let Some(waiting) = state.waiting.pop_front() else { break };
            let result = state.conclude(waiting.shape, waiting.start, waiting.leading, waiting.result.unwrap_or(Err(DROPPED)));
            drop(state);
            (waiting.answer)(result);
            state = self.state();
        }
        state.busy = false;
    }
}

impl State {
    fn conclude(&mut self, shape: Shape, start: bool, leading: bool, result: Result<Pixels, i32>) -> Result<(Pixels, bool), Fault> {
        if let Some(fault) = &self.fault {
            return Err(fault.clone());
        }
        let code = match result {
            Ok(pixels) => {
                (self.wrong, self.starts) = (0, 0);
                self.last = Some((shape, pixels.clone()));
                return Ok((pixels, true));
            }
            Err(code) => code,
        };
        self.hurt |= !leading;
        self.wrong += 1;
        self.starts += u32::from(start);
        let tired = self.wrong >= PATIENCE || self.starts >= STARTS;
        if let Some(fault) = judge(code).or_else(|| tired.then(|| Fault::Gone(format!("VideoToolbox can't handle the pictures ({code})")))) {
            self.fault = Some(fault.clone());
            return Err(fault);
        }
        let last = self.last.take().filter(|(other, _)| *other == shape).map(|(_, pixels)| pixels);
        let pixels = last.unwrap_or_else(|| grey(shape));
        self.last = Some((shape, pixels.clone()));
        Ok((pixels, false))
    }
}

/// When there is no picture to hand out instead.
fn grey(shape: Shape) -> Pixels {
    let (width, height) = shape.coded;
    let (sx, sy) = shape.sampling.shift();
    let sizes = [(width, height), (width >> sx, height >> sy), (width >> sx, height >> sy)];
    match shape.depth {
        8 => sizes.map(|(w, h)| Plane { data: vec![128u8; w * h], stride: w }).into(),
        depth => sizes.map(|(w, h)| Plane { data: vec![1u16 << (depth - 1); w * h], stride: w }).into(),
    }
}
