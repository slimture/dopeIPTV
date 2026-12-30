//! What is visible when, after seeks and when the clock in a live stream jumps.
use crate::tools::{Random, text};
use dopeplayer::text::{Content, Cue, Event, Line, SECOND, Span, Style, Text, Timeline};

fn cue(start: i64, end: Option<i64>, words: &str) -> Cue {
    let span = Span { text: words.into(), style: Style::default() };
    let content = Content::Text(Text { lines: vec![Line { spans: vec![span], cell: None }], ..Text::default() });
    Cue { start: start * SECOND, end: end.map(|e| e * SECOND), content }
}

fn seen(line: &mut Timeline, seconds: f64) -> String {
    let time = (seconds * SECOND as f64) as i64;
    line.visible(time).iter().map(|c| text(c).plain()).collect::<Vec<_>>().join("+")
}

#[test]
fn texter_som_overlappar() {
    let mut line = Timeline::of(vec![cue(1, Some(3), "a"), cue(2, Some(5), "b"), cue(2, Some(3), "c"), cue(9, Some(9), "tom")]);
    let shown: Vec<String> = (0..10).map(|t| seen(&mut line, t as f64)).collect();
    assert_eq!(shown, ["", "a", "a+b+c", "b", "b", "", "", "", "", ""]);
    let mut times = vec![0];
    while let Some(next) = line.next_change(*times.last().unwrap()) {
        times.push(next);
    }
    assert_eq!(times, [0, 1, 2, 3, 5].map(|t| t * SECOND));
    // The same text once more, as after a seek back, shows only once.
    line.push(Event::Cue(cue(2, Some(5), "b")));
    assert_eq!(seen(&mut line, 4.0), "b");
    // Higher layers lie on top.
    let mut high = cue(4, Some(5), "under");
    if let Content::Text(t) = &mut high.content {
        t.layer = -1;
    }
    line.push(Event::Cue(high));
    assert_eq!(seen(&mut line, 4.5), "under+b");
}

#[test]
fn sidor_ersatter_varandra() {
    let mut line = Timeline::new();
    line.push(Event::Page(cue(1, Some(61), "ett")));
    line.push(Event::Page(cue(4, None, "två")));
    line.push(Event::Clear(6 * SECOND));
    let shown: Vec<String> = (0..8).map(|t| seen(&mut line, t as f64)).collect();
    assert_eq!(shown, ["", "ett", "ett", "ett", "två", "två", "", ""]);
    // No new page comes: the limit applies.
    line.push(Event::Page(cue(10, Some(15), "tre")));
    assert_eq!(seen(&mut line, 14.0), "tre");
    assert_eq!(line.next_change(14 * SECOND), Some(15 * SECOND));
    // It is sent again, and applies longer.
    line.push(Event::Page(cue(14, Some(19), "tre")));
    assert_eq!((seen(&mut line, 18.0), seen(&mut line, 19.0)), ("tre".into(), "".into()));
}

#[test]
fn hopp_i_en_fil() {
    let mut line = Timeline::new();
    line.push(Event::Cue(cue(10, Some(20), "text")));
    line.push(Event::Page(cue(10, None, "sida")));
    assert_eq!(seen(&mut line, 12.0), "sida+text");
    line.seek();
    // The page may have been removed on the way, but the text itself says when it ends.
    assert_eq!(seen(&mut line, 15.0), "text");
    assert_eq!(seen(&mut line, 100.0), "");
    line.seek();
    line.push(Event::Page(cue(5, None, "tidig")));
    assert_eq!(seen(&mut line, 11.0), "tidig+text");
    line.clear();
    assert_eq!(seen(&mut line, 11.0), "");
}

/// Texts come in before they are shown, so the texts of the new clock come while the picture is still
/// on the old one.
#[test]
fn klockan_hoppar_bakat() {
    for back in [90, 1000] {
        let mut line = Timeline::new();
        line.push(Event::Page(cue(1000, None, "gammal")));
        assert_eq!(seen(&mut line, 1001.0), "gammal");
        line.push(Event::Page(cue(1005, None, "spöke")));
        let new = 1002 - back;
        line.push(Event::Page(cue(new, None, "ny")));
        line.push(Event::Page(cue(new + 3, None, "ny två")));
        assert_eq!(seen(&mut line, 1004.0), "gammal");
        assert_eq!(seen(&mut line, 1005.0), "spöke");
        assert_eq!(seen(&mut line, new as f64 + 0.5), "ny");
        line.push(Event::Clear((new + 6) * SECOND));
        assert_eq!(seen(&mut line, new as f64 + 3.5), "ny två");
        // When the new clock reaches the old one nothing old must turn up.
        assert_eq!(seen(&mut line, 1000.5), "");
        assert_eq!(seen(&mut line, 1005.5), "");
    }
}

/// No text has come for a long time when the clock jumps: the new page is later than the previous one,
/// but earlier than the picture.
#[test]
fn klockan_hoppar_bakat_efter_tystnad() {
    let mut line = Timeline::new();
    line.push(Event::Page(cue(100, Some(103), "gammal")));
    assert_eq!(seen(&mut line, 1000.0), "");
    line.push(Event::Page(cue(700, None, "ny")));
    assert_eq!(seen(&mut line, 1001.0), "", "bilden är inte där än");
    assert_eq!(seen(&mut line, 701.0), "ny");
    // The picture jumps before the text.
    let mut line = Timeline::new();
    line.push(Event::Page(cue(1000, None, "gammal")));
    assert_eq!(seen(&mut line, 1003.0), "gammal");
    assert_eq!(seen(&mut line, 500.0), "");
    line.push(Event::Page(cue(501, None, "ny")));
    assert_eq!(seen(&mut line, 502.0), "ny");
    assert_eq!(seen(&mut line, 1003.0), "ny");
}

#[test]
fn klockan_hoppar_framat_och_hackar() {
    let mut line = Timeline::new();
    line.push(Event::Page(cue(10, Some(70), "ett")));
    assert_eq!(seen(&mut line, 11.0), "ett");
    line.push(Event::Page(cue(5000, None, "två")));
    assert_eq!(seen(&mut line, 12.0), "ett");
    assert_eq!(seen(&mut line, 4999.0), "");
    assert_eq!(seen(&mut line, 5001.0), "två");
    // Only the time of the text jerks back, not the picture: the text must not get stuck.
    let mut line = Timeline::new();
    line.push(Event::Page(cue(10, None, "ett")));
    line.push(Event::Page(cue(8, None, "två")));
    assert_eq!(seen(&mut line, 10.0), "ett");
    line.push(Event::Page(cue(11, None, "tre")));
    assert_eq!(seen(&mut line, 11.0), "tre");
}

/// Against a slow but simple calculation, with random texts in random order.
#[test]
fn slumpade_texter_mot_enkel_utrakning() {
    let mut r = Random(5);
    for _ in 0..200 {
        let mut cues: Vec<Cue> = Vec::new();
        let mut line = Timeline::new();
        for n in 0..r.below(40) {
            let start = r.below(100) as i64;
            let cue = cue(start, Some(start + r.below(20) as i64), &n.to_string());
            cues.push(cue.clone());
            line.push(Event::Cue(cue));
        }
        for _ in 0..50 {
            let time = r.below(120) as i64 * SECOND;
            let mut want: Vec<&Cue> =
                cues.iter().filter(|c| c.start <= time && c.end.unwrap() > time).collect();
            want.sort_by_key(|c| c.start);
            assert_eq!(line.visible(time), want);
            let next = cues
                .iter()
                .filter(|c| c.end.unwrap() > c.start)
                .flat_map(|c| [c.start, c.end.unwrap()])
                .filter(|&t| t > time)
                .min();
            // An end far ahead can belong to a text that has not started.
            assert_eq!(line.next_change(time), next);
        }
    }
}

/// No one asks for the texts: the memory must still have a limit.
#[test]
fn vaxer_inte_utan_grans() {
    let mut line = Timeline::new();
    for n in 0..5000 {
        line.push(Event::Page(cue(n, None, &n.to_string())));
    }
    assert_eq!(seen(&mut line, 4999.0), "4999");
    assert_eq!(seen(&mut line, 100.0), "");
}
