//! Chapters in a film.

/// More than this means a broken file.
pub const MOST: usize = 10_000;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Chapter {
    /// In 90 kHz.
    pub start: u64,
    pub end: Option<u64>,
    pub title: Option<String>,
}

/// In order, and where the end is missing the next chapter or the end of the film takes over.
pub fn complete(mut chapters: Vec<Chapter>, duration: Option<u64>) -> Vec<Chapter> {
    chapters.sort_by_key(|c| c.start);
    let starts: Vec<u64> = chapters.iter().skip(1).map(|c| c.start).collect();
    for (at, chapter) in chapters.iter_mut().enumerate() {
        let next = starts.get(at).copied().or(duration).map(|t| t.max(chapter.start));
        chapter.end = chapter.end.filter(|&e| e > chapter.start).or(next);
    }
    chapters
}
