//! Picture and sound from separate addresses, on the same clock. The sound is fetched in its own
//! thread, so that an interruption in one does not stop the other.
use super::error::{Error, Kind};
use super::http::Note;
use super::{Chunk, Feed, cancel::Cancel};
use crate::demux::auto::PAIR;
use std::collections::VecDeque;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::Duration;

/// This much of the sound is fetched ahead.
const MOST: usize = 1 << 20;
/// How long the picture waits for sound that has not arrived, in each read.
const NAP: Duration = Duration::from_millis(30);

enum Order {
    Offset(u64),
    Time(i64),
}

#[derive(Default)]
struct Queue {
    chunks: VecDeque<(Chunk, Vec<u8>)>,
    bytes: usize,
    /// How far into the first one has been read, and where in the file that is.
    inside: usize,
    at: u64,
    order: Option<Order>,
    /// Incremented at every seek. What is read in the meantime does not count.
    epoch: u64,
    length: Option<u64>,
    can_seek_time: bool,
    missing: u64,
    ended: bool,
    quit: bool,
}

struct Shared {
    queue: Mutex<Queue>,
    changed: Condvar,
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, Queue> {
        self.queue.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn wait<'a>(&self, queue: MutexGuard<'a, Queue>, time: Duration) -> MutexGuard<'a, Queue> {
        self.changed.wait_timeout(queue, time).unwrap_or_else(|e| e.into_inner()).0
    }
}

/// The sound, which is fetched alongside.
struct Beside {
    shared: Arc<Shared>,
    cancel: Cancel,
    thread: Option<JoinHandle<()>>,
}

impl Beside {
    fn new(feed: Feed) -> Self {
        let shared = Arc::new(Shared { queue: Mutex::default(), changed: Condvar::new() });
        let (s, cancel) = (shared.clone(), feed.cancel());
        Self { shared, cancel, thread: Some(std::thread::spawn(move || fetch(feed, &s))) }
    }

    /// Is there anything, or will there be shortly?
    fn is_ready(&self, patience: Duration) -> bool {
        let mut queue = self.shared.lock();
        if queue.chunks.is_empty() {
            queue = self.shared.wait(queue, patience);
        }
        !queue.chunks.is_empty()
    }

    fn take(&self, out: &mut [u8]) -> Option<Chunk> {
        let mut queue = self.shared.lock();
        let inside = queue.inside;
        let (chunk, data) = queue.chunks.front()?;
        let chunk = if let Chunk::Data(_) = chunk {
            let count = (data.len() - inside).min(out.len());
            out[..count].copy_from_slice(&data[inside..inside + count]);
            let whole = inside + count == data.len();
            queue.skip(count);
            if !whole {
                return Some(Chunk::Data(count));
            }
            Chunk::Data(count)
        } else {
            let chunk = *chunk;
            queue.chunks.pop_front();
            chunk
        };
        drop(queue);
        self.shared.changed.notify_all();
        Some(chunk)
    }

    fn go(&self, order: Order) {
        let mut queue = self.shared.lock();
        // A little further ahead is already here.
        if let Order::Offset(to) = order
            && queue.order.is_none()
            && queue.chunks.iter().all(|c| matches!(c.0, Chunk::Data(_)))
            && let Some(skip) = to.checked_sub(queue.at).filter(|s| (*s as usize) < queue.bytes)
        {
            queue.skip(skip as usize);
            return self.shared.changed.notify_all();
        }
        queue.chunks.clear();
        (queue.bytes, queue.inside, queue.ended) = (0, 0, false);
        if let Order::Offset(to) = order {
            queue.at = to;
        }
        queue.order = Some(order);
        queue.epoch += 1;
        drop(queue);
        self.shared.changed.notify_all();
    }
}

impl Queue {
    /// Removes data from the start.
    fn skip(&mut self, mut count: usize) {
        self.bytes -= count;
        self.at += count as u64;
        while let Some((_, data)) = self.chunks.front().filter(|c| count > 0 && matches!(c.0, Chunk::Data(_))) {
            let left = data.len() - self.inside;
            if count < left {
                self.inside += count;
                return;
            }
            (count, self.inside) = (count - left, 0);
            self.chunks.pop_front();
        }
    }
}

impl Drop for Beside {
    fn drop(&mut self) {
        // The account must be free when we are done here.
        self.shared.lock().quit = true;
        self.cancel.cancel();
        self.shared.changed.notify_all();
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

fn fetch(mut feed: Feed, shared: &Shared) {
    let mut part = vec![0; 64 << 10];
    loop {
        let mut queue = shared.lock();
        while !queue.quit && queue.order.is_none() && (queue.ended || queue.bytes > MOST) {
            queue = shared.wait(queue, Duration::from_secs(1));
        }
        if queue.quit {
            return;
        }
        let (order, epoch) = (queue.order.take(), queue.epoch);
        drop(queue);
        let sought = match order {
            Some(Order::Offset(to)) => feed.seek(to),
            Some(Order::Time(time)) => {
                feed.seek_time(time);
                Ok(())
            }
            None => Ok(()),
        };
        let result = sought.and_then(|()| feed.read(&mut part));
        let mut queue = shared.lock();
        if queue.epoch != epoch {
            continue;
        }
        (queue.length, queue.can_seek_time, queue.missing) = (feed.length(), feed.can_seek_time(), feed.missing());
        match result {
            Ok(Chunk::Nothing) => continue,
            Ok(Chunk::Data(count)) => {
                queue.bytes += count;
                queue.chunks.push_back((Chunk::Data(count), part[..count].to_vec()));
            }
            Ok(Chunk::End) => (queue.ended, _) = (true, queue.chunks.push_back((Chunk::End, Vec::new()))),
            Ok(chunk) => queue.chunks.push_back((chunk, Vec::new())),
            Err(error) => {
                // The picture goes on without sound.
                (queue.ended, _) = (true, queue.chunks.push_back((Chunk::End, Vec::new())));
                if !error.is_cancelled() {
                    feed.note(Note::Apart(error));
                }
            }
        }
        shared.changed.notify_all();
    }
}

pub struct Pair {
    pub picture: Feed,
    sound: Beside,
    /// The stream that is behind, and whether it is the only one that may be read.
    turn: (usize, bool),
    /// The one the latest data belonged to, and the picture's own.
    told: usize,
    lane: usize,
    /// The picture and the sound have ended.
    done: [bool; 2],
}

impl Pair {
    pub fn new(picture: Feed, sound: Feed) -> Self {
        Self { picture, sound: Beside::new(sound), turn: (0, false), told: 0, lane: 0, done: [false; 2] }
    }

    pub fn turn(&mut self, lane: usize, only: bool) {
        self.turn = (lane, only);
    }

    /// The length of the file that the latest data came from.
    pub fn length_here(&self) -> Option<u64> {
        if self.told == PAIR { self.sound.shared.lock().length } else { self.picture.length() }
    }

    pub fn can_seek_time(&self) -> bool {
        self.picture.can_seek_time() && self.sound.shared.lock().can_seek_time
    }

    pub fn missing(&self) -> u64 {
        self.picture.missing() + self.sound.shared.lock().missing
    }

    pub fn seek_time(&mut self, time: i64) {
        self.done = [false; 2];
        self.picture.seek_time(time);
        // The sound must be there from the start of the segment, where the picture starts.
        let from = self.picture.place_in_list().map_or(time, |t| t.min(time));
        self.sound.go(Order::Time(from));
    }

    pub fn seek(&mut self, lane: usize, offset: u64) -> Result<(), Error> {
        self.done[usize::from(lane == PAIR)] = false;
        if lane != PAIR {
            return self.picture.seek(offset);
        }
        self.sound.go(Order::Offset(offset));
        Ok(())
    }

    fn say(&mut self, lane: usize) -> Option<Chunk> {
        (std::mem::replace(&mut self.told, lane) != lane).then_some(Chunk::Lane(lane))
    }

    fn end(&mut self, which: usize) -> Chunk {
        self.done[which] = true;
        if self.done[1 - which] { Chunk::End } else { Chunk::Done }
    }

    pub fn read(&mut self, out: &mut [u8]) -> Result<Chunk, Error> {
        if self.done == [true; 2] {
            return Ok(Chunk::End);
        }
        let (lane, only) = self.turn;
        if self.done[0] || lane == PAIR && !self.done[1] {
            if self.sound.is_ready(if self.done[0] || only { 3 * NAP } else { NAP }) {
                if let Some(lane) = self.say(PAIR) {
                    return Ok(lane);
                }
                return Ok(match self.sound.take(out) {
                    Some(Chunk::End) => self.end(1),
                    // The picture says what the clock is, and there is always only one stream.
                    Some(Chunk::At(_) | Chunk::Lane(_)) | None => Chunk::Nothing,
                    Some(chunk) => chunk,
                });
            }
            if self.picture.cancel().is_cancelled() {
                return Err(Kind::Cancelled.into());
            }
            if self.done[0] || only {
                return Ok(Chunk::Nothing);
            }
        }
        if let Some(lane) = self.say(self.lane) {
            return Ok(lane);
        }
        Ok(match self.picture.read(out)? {
            Chunk::End => self.end(0),
            Chunk::Lane(lane) => {
                (self.told, self.lane) = (lane, lane);
                Chunk::Lane(lane)
            }
            chunk => chunk,
        })
    }
}
