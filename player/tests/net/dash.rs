//! DASH: the choice of quality, sound and text, and what is wrong in an MPD.
use super::server::{Server, respond};
use super::{everything, hasty};
use dopeplayer::demux::Codec;
use dopeplayer::net::{Chunk, Feed, Options, http::Note};
use std::time::Duration;

fn mpd(more: &str, body: &str) -> String {
    format!("<?xml version='1.0'?><!-- hej -->\n<MPD {more}><Period id='1'>{body}</Period></MPD>")
}

#[test]
fn tar_en_lattare_kvalitet_nar_natet_ar_langsamt() {
    // The light one has other numbers on its segments, and they are twice as long.
    let text = mpd("mediaPresentationDuration='PT1.6S'", "<AdaptationSet contentType='video' mimeType='video/mp2t'>\
        <Representation id='tung' bandwidth='400000'><SegmentTemplate media='$RepresentationID$/$Number$' timescale='10' duration='1' startNumber='100'/></Representation>\
        <Representation id='latt' bandwidth='100000'><SegmentTemplate media='$RepresentationID$/$Number$' timescale='10' duration='2'/></Representation></AdaptationSet>");
    let server = Server::single(move |r, s| {
        if r.path == "/m" {
            return respond(s, "200 OK", "", text.as_bytes());
        }
        std::thread::sleep(Duration::from_millis(if r.path.starts_with("/tung") { 170 } else { 5 }));
        respond(s, "200 OK", "", &super::packets(20))
    });
    let mut feed = Feed::new(&server.url("/m"), hasty()).unwrap();
    let (_, events) = everything(&mut feed).unwrap();
    let asked: Vec<String> = server.requests().iter().map(|r| r.path.clone()).collect();
    // After 0.2 seconds the light one continues at the same place.
    assert_eq!(asked, ["/m", "/tung/100", "/tung/101", "/latt/2", "/latt/3", "/latt/4", "/latt/5", "/latt/6", "/latt/7", "/latt/8"]);
    assert_eq!(events.iter().filter(|e| **e == Chunk::New).count(), 1);
    assert_eq!((feed.duration(), feed.can_seek_time()), (Some(144_000), true));
    let notes: Vec<Note> = feed.notes().lock().unwrap().drain(..).map(|n| n.1).collect();
    assert_eq!(notes, [Note::Quality { rate: 100_000, height: 0, better: false }]);
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

#[test]
fn ljud_och_text_att_valja_pa() {
    let sound = |id: &str, more: &str| {
        format!("<AdaptationSet mimeType='audio/mp4' {more}<SegmentTemplate media='{id}/$RepresentationID$/$Number$' duration='1'/>\
            <Representation id='l' bandwidth='64000'/><Representation id='h' bandwidth='128000'/></AdaptationSet>")
    };
    let body = [
        "<AdaptationSet mimeType='video/mp4'><EssentialProperty schemeIdUri='http://dashif.org/guidelines/trickmode' value='1'/><Representation id='snabb' bandwidth='1'/></AdaptationSet>",
        "<AdaptationSet mimeType='video/mp4' codecs='avc1.4d401f'><SegmentTemplate media='bild/$Number$' duration='1'/><Representation id='b' bandwidth='9'/></AdaptationSet>",
        &sound("en", "lang='en' codecs='ec-3'><Label>English &amp; mer</Label><Role schemeIdUri='urn:mpeg:dash:role:2011' value='main'/>"),
        &sound("sv", "lang='sv' codecs='mp4a.40.2'>"),
        &sound("syn", "lang='sv' codecs='mp4a.40.2'><Accessibility schemeIdUri='urn:tva:metadata:cs:AudioPurposeCS:2007' value='1'/>"),
        "<AdaptationSet mimeType='text/vtt' lang='sv'><Representation id='t'><BaseURL>text.vtt?a=1&amp;b=2</BaseURL></Representation></AdaptationSet>",
        "<AdaptationSet mimeType='application/ttml+xml' lang='fi'><Representation id='x'><BaseURL>x</BaseURL></Representation></AdaptationSet>",
        // Only pictures, and those we cannot show.
        "<AdaptationSet mimeType='application/mp4' codecs='stpp.ttml.im1i' lang='da'><Representation id='y'><BaseURL>y</BaseURL></Representation></AdaptationSet>",
    ];
    let text = mpd("mediaPresentationDuration='PT3S'", &body.concat());
    let server = Server::single(move |r, s| match r.path.as_str() {
        "/m" => respond(s, "200 OK", "", text.as_bytes()),
        "/text.vtt?a=1&b=2" => respond(s, "200 OK", "", b"WEBVTT\n\n00:01.000 --> 00:02.000\nhej\n"),
        _ => respond(s, "200 OK", "", &super::packets(3)),
    });
    let mut feed = Feed::new(&server.url("/m"), Options { languages: vec!["swe".into()], ..hasty() }).unwrap();
    let mut part = vec![0; 64 << 10];
    feed.read(&mut part).unwrap();
    let listed: Vec<_> = feed.listed().into_iter().map(|l| (l.codec, l.info.name, l.info.language.unwrap(), l.info.described, l.info.default)).collect();
    let row = |codec, name: &str, language: &str, described, default| (codec, name.to_owned(), language.to_owned(), described, default);
    assert_eq!(listed, [
        row(Codec::Eac3, "English & mer", "en", false, true),
        row(Codec::Aac, "", "sv", false, false),
        row(Codec::Aac, "", "sv", true, false),
        row(Codec::WebVtt, "", "sv", false, false),
        row(Codec::Ttml, "", "fi", false, false),
    ]);
    feed.choose(true, Some(4), None);
    everything(&mut feed).unwrap();
    let mut asked: Vec<String> = server.requests().iter().map(|r| r.path.clone()).collect();
    asked.sort();
    assert_eq!(asked, ["/bild/1", "/bild/2", "/bild/3", "/m", "/sv/h/1", "/sv/h/2", "/sv/h/3", "/text.vtt?a=1&b=2"]);
    assert_eq!((server.most_open(), server.refused()), (1, 0));
    // Without a picture only the sound is fetched, and that as the main stream.
    let asked = |language: &str| {
        let before = server.requests().len();
        let mut feed = Feed::new(&server.url("/m"), Options { languages: vec![language.into()], only_sound: true, ..hasty() }).unwrap();
        assert_eq!(everything(&mut feed).unwrap().0, super::packets(3).repeat(3));
        server.requests()[before..].iter().map(|r| r.path.clone()).collect::<Vec<_>>()
    };
    assert_eq!(asked("swe"), ["/m", "/sv/h/1", "/sv/h/2", "/sv/h/3"]);
    assert_eq!(asked("fin"), ["/m", "/en/h/1", "/en/h/2", "/en/h/3"]);
}

#[test]
fn fel_i_beskrivningen_sags_utan_adressen() {
    let server = Server::new(|r, s| {
        let text = match &r.path[8..] {
            "tom" => mpd("", ""),
            "avhuggen" => "<?xml version='1.0'?>\n<MPD><Period>".into(),
            "sida" => format!("<?xml version='1.0'?>\n<!DOCTYPE html><html>{}</html>", " ".repeat(20_000)),
            "utan" => mpd("", "<AdaptationSet mimeType='video/mp4'><SegmentTemplate media='$Number$' duration='1'/><Representation id='a'/></AdaptationSet>"),
            "register" => mpd("", "<AdaptationSet mimeType='video/mp4'><Representation id='a'><BaseURL>hemlig2</BaseURL><SegmentBase indexRange='10-29'/></Representation></AdaptationSet>"),
            _ => return super::server::file(r, s, &[7; 100]),
        };
        respond(s, "200 OK", "", text.as_bytes())
    });
    for (path, why) in [("tom", "nothing to play"), ("avhuggen", "MPD"), ("sida", "neither picture"), ("utan", "the length is missing"), ("register", "index")] {
        let mut feed = Feed::new(&server.url(&format!("/hemlig/{path}")), Options { waits: 0.0, ..hasty() }).unwrap();
        let error = everything(&mut feed).unwrap_err().to_string();
        assert!(error.contains(why) && !error.contains("hemlig"), "{path}: {error}");
    }
}
