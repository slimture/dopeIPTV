//! Kapitel i en film.

/// Fler än så är det en trasig fil.
pub const MOST: usize = 10_000;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Chapter {
    /// I 90 kHz.
    pub start: u64,
    pub end: Option<u64>,
    pub title: Option<String>,
}

/// I ordning, och där slutet saknas tar nästa kapitel eller filmens slut vid.
pub fn complete(mut chapters: Vec<Chapter>, duration: Option<u64>) -> Vec<Chapter> {
    chapters.sort_by_key(|c| c.start);
    let starts: Vec<u64> = chapters.iter().skip(1).map(|c| c.start).collect();
    for (at, chapter) in chapters.iter_mut().enumerate() {
        let next = starts.get(at).copied().or(duration).map(|t| t.max(chapter.start));
        chapter.end = chapter.end.filter(|&e| e > chapter.start).or(next);
    }
    chapters
}
