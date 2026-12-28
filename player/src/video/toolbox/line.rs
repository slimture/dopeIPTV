//! Kön av bilder som väntar på svar. Den ser till att svaren kommer i ordning,
//! och avgör vad ett fel betyder.
use super::surface::Buffer;
use super::{Answer, DROPPED, Fault, Shape, Surface, judge};
use crate::video::{Pixels, Plane};
use std::collections::VecDeque;
use std::sync::{Arc, Mutex, MutexGuard};

/// Så många bilder i rad får bli fel innan programvaran får ta över.
const PATIENCE: u32 = 50;
/// Så många startpunkter i rad.
const STARTS: u32 = 2;

struct Waiting {
    number: usize,
    shape: Shape,
    start: bool,
    /// Väntas bli fel, och ingen annan bild behöver den.
    leading: bool,
    hidden: bool,
    direct: bool,
    answer: Answer,
    result: Option<Result<Pixels, i32>>,
}

#[derive(Default)]
struct State {
    next: usize,
    /// Gäller bilderna som ställs i kön från och med nu.
    direct: bool,
    waiting: VecDeque<Waiting>,
    /// Någon tråd lämnar ut svar just nu.
    busy: bool,
    fault: Option<Fault>,
    /// Något gick fel sedan `take_hurt`.
    hurt: bool,
    /// Fel sedan den senaste hela bilden, alla och på startpunkter.
    wrong: u32,
    starts: u32,
    /// Lämnas i stället för en bild som inte gick att avkoda.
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

    /// Bilderna från och med nu får ritas utan att gå genom datorns minne.
    pub fn set_direct(&self, on: bool) {
        self.state().direct = on;
    }

    pub fn take_hurt(&self) -> bool {
        std::mem::take(&mut self.state().hurt)
    }

    /// Ställer bilden i kön och ger dess nummer.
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
                state.fault.get_or_insert(Fault::Never("VideoToolbox gav en bild i fel storlek".into()));
                None
            }
            // Strömmen kan be om den senare, och då måste den finnas.
            Err(DROPPED) if state.waiting[at].hidden => {
                state.fault.get_or_insert(Fault::Never("VideoToolbox lämnar inte ut dolda bilder".into()));
                None
            }
            Err(code) => Some(Err(code)),
        };
        self.settle(state);
    }

    /// Lämnar ut det som är klart, utan låset: den som får svaret kan behöva
    /// andra lås.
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
        if let Some(fault) = judge(code).or_else(|| tired.then(|| Fault::Gone(format!("VideoToolbox klarar inte bilderna ({code})")))) {
            self.fault = Some(fault.clone());
            return Err(fault);
        }
        let last = self.last.take().filter(|(other, _)| *other == shape).map(|(_, pixels)| pixels);
        let pixels = last.unwrap_or_else(|| grey(shape));
        self.last = Some((shape, pixels.clone()));
        Ok((pixels, false))
    }
}

/// När det inte finns någon bild att lämna i stället.
fn grey(shape: Shape) -> Pixels {
    let (width, height) = shape.coded;
    let (sx, sy) = shape.sampling.shift();
    let sizes = [(width, height), (width >> sx, height >> sy), (width >> sx, height >> sy)];
    match shape.depth {
        8 => sizes.map(|(w, h)| Plane { data: vec![128u8; w * h], stride: w }).into(),
        depth => sizes.map(|(w, h)| Plane { data: vec![1u16 << (depth - 1); w * h], stride: w }).into(),
    }
}
