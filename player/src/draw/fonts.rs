//! The system's fonts: which one has which characters, and the glyphs already drawn.
use super::bidi;
use super::font::{Face, Font, Glyph};
use super::script::{self, Flow, Kind, SCRIPTS, Script};
use super::unicode;
use std::collections::{HashMap, HashSet};
use std::ops::Range;
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::sync::Mutex;

/// Tried in turn, for Latin and everything the others lack.
const FILES: &[&str] = &[
    "/usr/share/fonts/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/google-noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
    "/usr/share/fonts/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/System/Library/Fonts/Geneva.ttf",
    "C:\\Windows\\Fonts\\segoeui.ttf",
    "C:\\Windows\\Fonts\\arial.ttf",
    "/system/fonts/Roboto-Regular.ttf",
    "/system/fonts/NotoSans-Regular.ttf",
    "/system/fonts/DroidSans.ttf",
];
/// Where the Noto fonts usually are.
const NOTO: &[&str] = &["/usr/share/fonts/noto/", "/usr/share/fonts/truetype/noto/", "/usr/share/fonts/google-noto/", "/system/fonts/"];
const MAC: &str = "/System/Library/Fonts/";
const WINDOWS: &str = "C:\\Windows\\Fonts\\";

/// Script, and what the font is called on the Mac and in Windows. From Apple's and
/// Microsoft's lists, not tested there.
const OTHERS: &[(&str, &str, &str)] = &[
    ("Armenian", "NotoSansArmenian.ttc", "segoeui.ttf"),
    ("Hebrew", "SFHebrew.ttf", "segoeui.ttf"),
    ("Arabic", "SFArabic.ttf", "segoeui.ttf"),
    ("Syriac", "Supplemental/NotoSansSyriac-Regular.ttf", "seguihis.ttf"),
    ("Thaana", "Supplemental/NotoSansThaana-Regular.ttf", "mvboli.ttf"),
    ("NKo", "Supplemental/NotoSansNKo-Regular.ttf", "ebrima.ttf"),
    ("Devanagari", "Kohinoor.ttc", "Nirmala.ttf"),
    ("Bengali", "KohinoorBangla.ttc", "Nirmala.ttf"),
    ("Gurmukhi", "MuktaMahee.ttc", "Nirmala.ttf"),
    ("Gujarati", "KohinoorGujarati.ttc", "Nirmala.ttf"),
    ("Oriya", "NotoSansOriya.ttc", "Nirmala.ttf"),
    ("Tamil", "Supplemental/Tamil Sangam MN.ttc", "Nirmala.ttf"),
    ("Telugu", "KohinoorTelugu.ttc", "Nirmala.ttf"),
    ("Kannada", "NotoSansKannada.ttc", "Nirmala.ttf"),
    ("Malayalam", "Supplemental/Malayalam Sangam MN.ttc", "Nirmala.ttf"),
    ("Sinhala", "Supplemental/Sinhala Sangam MN.ttc", "Nirmala.ttf"),
    ("Thai", "Supplemental/Tahoma.ttf", "LeelawUI.ttf"),
    ("Lao", "Supplemental/Lao Sangam MN.ttf", "LeelawUI.ttf"),
    ("Tibetan", "Supplemental/Kailasa.ttc", "himalaya.ttf"),
    ("Myanmar", "NotoSansMyanmar.ttc", "mmrtext.ttf"),
    ("Georgian", "SFGeorgian.ttf", "segoeui.ttf"),
    ("Ethiopic", "Supplemental/Kefa.ttc", "ebrima.ttf"),
    ("Khmer", "Supplemental/Khmer Sangam MN.ttf", "LeelawUI.ttf"),
    ("Mongolian", "Supplemental/NotoSansMongolian-Regular.ttf", "monbaiti.ttf"),
    ("Cherokee", "Supplemental/Plantagenet Cherokee.ttf", "gadugi.ttf"),
    ("CanadianAboriginal", "Supplemental/EuphemiaCAS.ttc", "gadugi.ttf"),
    ("Yi", "Supplemental/NotoSansYi-Regular.ttf", "msyi.ttf"),
];
/// Musical notes, arrows and other things that do not belong to a script.
const SYMBOLS: &[&str] = &[
    "/usr/share/fonts/noto/NotoSansSymbols-Regular.ttf",
    "/usr/share/fonts/noto/NotoSansSymbols2-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansSymbols-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansSymbols2-Regular.ttf",
    "/usr/share/fonts/google-noto/NotoSansSymbols2-Regular.ttf",
    "/usr/share/fonts/noto/NotoEmoji-Regular.ttf",
    "/System/Library/Fonts/Apple Symbols.ttf",
    "C:\\Windows\\Fonts\\seguisym.ttf",
    "C:\\Windows\\Fonts\\seguiemj.ttf",
];

/// The same Chinese character looks different in different countries.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Region {
    Japan,
    Korea,
    /// Simplified Chinese.
    China,
    /// Traditional Chinese.
    Taiwan,
}

/// Noto has all countries in one file, in this order.
const DENSE: &[(&str, &str)] = &[
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc"),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
    ("/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc", "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc"),
    ("/system/fonts/NotoSansCJK-Regular.ttc", ""),
];

impl Region {
    /// Other systems have one file per country: regular and bold.
    fn files(self) -> &'static [(&'static str, &'static str)] {
        match self {
            Self::Japan => &[
                ("/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc", "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc"),
                ("C:\\Windows\\Fonts\\YuGothR.ttc", "C:\\Windows\\Fonts\\YuGothB.ttc"),
                ("C:\\Windows\\Fonts\\meiryo.ttc", "C:\\Windows\\Fonts\\meiryob.ttc"),
                ("C:\\Windows\\Fonts\\msgothic.ttc", ""),
            ],
            Self::Korea => &[
                ("/System/Library/Fonts/AppleSDGothicNeo.ttc", ""),
                ("C:\\Windows\\Fonts\\malgun.ttf", "C:\\Windows\\Fonts\\malgunbd.ttf"),
            ],
            Self::China => &[
                ("/System/Library/Fonts/Hiragino Sans GB.ttc", ""),
                ("/System/Library/Fonts/STHeiti Light.ttc", "/System/Library/Fonts/STHeiti Medium.ttc"),
                ("C:\\Windows\\Fonts\\msyh.ttc", "C:\\Windows\\Fonts\\msyhbd.ttc"),
                ("C:\\Windows\\Fonts\\simsun.ttc", ""),
            ],
            Self::Taiwan => &[
                ("/System/Library/Fonts/STHeiti Light.ttc", "/System/Library/Fonts/STHeiti Medium.ttc"),
                ("C:\\Windows\\Fonts\\msjh.ttc", "C:\\Windows\\Fonts\\msjhbd.ttc"),
            ],
        }
    }

    /// From the name of the language, such as `ja`, `zh-Hant` or `chi`.
    fn named(name: &str) -> Option<Self> {
        let has = |parts: &[&str]| parts.iter().any(|p| name.contains(p));
        match name.get(..2)? {
            "ja" | "jp" => Some(Self::Japan),
            "ko" => Some(Self::Korea),
            "zh" | "ch" | "yu" if has(&["hant", "tw", "hk", "mo"]) => Some(Self::Taiwan),
            // Just "Chinese" does not say which one. Then the text decides.
            "zh" | "ch" if has(&["hans", "cn", "sg"]) => Some(Self::China),
            _ => None,
        }
    }

    /// From the text: characters used in only one place.
    fn seen(text: &[char]) -> Option<Self> {
        const CHINA: &str = "这说们来时为对国会个过后发还没么样听见现让给谁吗吧东车长门问间关开爱话钱点儿应该认识觉头乐买卖书学写";
        const TAIWAN: &str = "這說們來時為對國會個過後發還沒麼樣聽見現讓給誰嗎東車長門問間關開愛話錢點兒應該認識覺頭樂買賣書學寫";
        let (mut china, mut taiwan) = (0, 0);
        for &c in text.iter().filter(|&&c| c >= '\u{1100}') {
            match c {
                '\u{3041}'..='\u{30ff}' | '\u{ff66}'..='\u{ff9f}' if c != '・' => return Some(Self::Japan),
                '\u{1100}'..='\u{11ff}' | '\u{ac00}'..='\u{d7ff}' | '\u{3130}'..='\u{318f}' => return Some(Self::Korea),
                '\u{4e00}'..='\u{9fff}' => {
                    let (a, b) = (CHINA.contains(c), TAIWAN.contains(c));
                    china += u32::from(a && !b);
                    taiwan += u32::from(b && !a);
                }
                _ => {}
            }
        }
        match china.cmp(&taiwan) {
            std::cmp::Ordering::Greater => Some(Self::China),
            std::cmp::Ordering::Less => Some(Self::Taiwan),
            std::cmp::Ordering::Equal => None,
        }
    }
}

/// Languages whose letters look different from the same script in other languages.
const LANGUAGES: &[(&str, &str, [u8; 4])] = &[
    ("ur", "urd", *b"URD "), ("fa", "fas", *b"FAR "), ("fa", "per", *b"FAR "), ("sd", "snd", *b"SND "),
    ("sr", "srp", *b"SRB "), ("mk", "mkd", *b"MKD "), ("bg", "bul", *b"BGR "), ("ro", "ron", *b"ROM "),
    ("ro", "rum", *b"ROM "), ("tr", "tur", *b"TRK "), ("az", "aze", *b"AZE "), ("nl", "nld", *b"NLD "),
    ("pl", "pol", *b"PLK "), ("ca", "cat", *b"CAT "), ("mr", "mar", *b"MAR "), ("ne", "nep", *b"NEP "),
];

/// No more drawn glyphs than this are kept.
const MOST_BYTES: usize = 24 << 20;
const MOST_FILES: usize = 4000;

/// A piece of text with the same size and style. Ends before the character `end`.
#[derive(Debug, Clone, Copy)]
pub struct Part {
    pub end: usize,
    pub size: f32,
    pub face: Face,
}

/// A glyph at its position in a cluster.
#[derive(Debug, Clone, Copy)]
pub struct Piece {
    font: u16,
    glyph: u16,
    /// The font has no bold variant.
    fake: bool,
    /// Placed to a quarter of a pixel, for scripts where the letters are connected.
    fine: bool,
    pub x: f32,
    pub y: f32,
}

/// One or more characters that belong together and are drawn together.
#[derive(Debug, Clone)]
pub struct Cluster {
    /// The characters in the line, and the glyphs in the list from `line`.
    pub text: Range<usize>,
    pub pieces: (usize, usize),
    pub advance: f32,
    /// Even from left to right, odd the other way.
    pub level: u8,
}

#[derive(PartialEq, Eq, Hash)]
struct Key {
    font: u16,
    glyph: u16,
    size: u32,
    italic: bool,
    fake: bool,
    grow: u32,
    right: u8,
}

struct Entry {
    path: PathBuf,
    face: usize,
    /// Not read until it is needed.
    font: Option<Option<Rc<Font>>>,
}

/// The system's fonts, with the glyphs already drawn.
pub struct Fonts {
    entries: Vec<Entry>,
    /// Where in the list each file, and each font in it, is.
    places: HashMap<PathBuf, Vec<(usize, u16)>>,
    base: Vec<u16>,
    chosen: HashMap<(char, bool), (u16, bool)>,
    drawn: HashMap<Key, Rc<Glyph>>,
    bytes: usize,
    region: Region,
    /// The language is known, so the text does not have to decide.
    settled: bool,
    language: Option<[u8; 4]>,
    /// All files on the computer and which characters they have, if nothing else helped.
    found: Option<Vec<(u16, Vec<(u32, u32)>)>>,
    /// Characters that no font on the computer has.
    absent: HashSet<char>,
}

/// The bold variant has almost the same name.
fn bold_name(path: &str) -> Option<String> {
    let windows = path.strip_prefix(WINDOWS).and_then(|name| {
        Some(match name {
            "segoeui.ttf" => "segoeuib.ttf",
            "arial.ttf" => "arialbd.ttf",
            "Nirmala.ttf" => "NirmalaB.ttf",
            "LeelawUI.ttf" => "LeelaUIb.ttf",
            "mmrtext.ttf" => "mmrtextb.ttf",
            "ebrima.ttf" => "ebrimabd.ttf",
            "gadugi.ttf" => "gadugib.ttf",
            _ => return None,
        })
    });
    match path {
        _ if path.starts_with(WINDOWS) => windows.map(|name| format!("{WINDOWS}{name}")),
        "/System/Library/Fonts/Supplemental/Arial.ttf" => Some("/System/Library/Fonts/Supplemental/Arial Bold.ttf".into()),
        "/System/Library/Fonts/Supplemental/Tahoma.ttf" => Some("/System/Library/Fonts/Supplemental/Tahoma Bold.ttf".into()),
        _ if path.contains("-Regular") => Some(path.replace("-Regular", "-Bold")),
        _ => path.strip_suffix(".ttf").map(|p| format!("{p}-Bold.ttf")),
    }
}

/// Where a system has fonts, besides the known places.
fn folders() -> Vec<PathBuf> {
    let home = std::env::var_os("HOME").map(PathBuf::from);
    let own = [".local/share/fonts", ".fonts", "Library/Fonts"].into_iter().filter_map(|p| Some(home.as_ref()?.join(p)));
    let local = std::env::var_os("LOCALAPPDATA").map(|p| PathBuf::from(p).join("Microsoft\\Windows\\Fonts"));
    let all = ["/usr/share/fonts", "/usr/local/share/fonts", MAC, "/Library/Fonts", WINDOWS, "/system/fonts"];
    own_folder().into_iter().chain(all.into_iter().map(place)).chain(own).chain(local).collect()
}

/// Windows is not always on C.
fn place(path: &str) -> PathBuf {
    let root = if cfg!(windows) { std::env::var_os("SystemRoot") } else { None };
    match (path.strip_prefix("C:\\Windows\\"), root) {
        (Some(rest), Some(root)) => PathBuf::from(root).join(rest),
        _ => path.into(),
    }
}

/// The program's own fonts, which take precedence over the system's.
static OWN: Mutex<Option<PathBuf>> = Mutex::new(None);

fn own_folder() -> Option<PathBuf> {
    OWN.lock().unwrap_or_else(|e| e.into_inner()).clone()
}

/// False if there is no font there. Then nothing changes.
pub fn use_folder(folder: Option<&str>) -> bool {
    let mut files = Vec::new();
    if let Some(folder) = folder {
        walk(Path::new(folder), 0, &mut files);
        if !files.iter().any(|f| f.to_str().and_then(|f| Font::open(f, 0)).is_some()) {
            return false;
        }
    }
    *OWN.lock().unwrap_or_else(|e| e.into_inner()) = folder.map(PathBuf::from);
    true
}

/// The computer's language, which decides how Chinese characters look when the text does not.
fn locale() -> Option<String> {
    let set = ["LC_ALL", "LC_MESSAGES", "LANG"].iter().find_map(|v| std::env::var(v).ok().filter(|v| !v.is_empty()));
    #[cfg(windows)]
    let set = set.or_else(|| {
        #[link(name = "kernel32", kind = "raw-dylib")]
        unsafe extern "system" {
            fn GetUserDefaultLocaleName(out: *mut u16, size: i32) -> i32;
        }
        let mut name = [0; 85];
        // SAFETY: the buffer is as long as stated.
        let length = unsafe { GetUserDefaultLocaleName(name.as_mut_ptr(), 85) };
        String::from_utf16(&name[..(length - 1).max(0) as usize]).ok()
    });
    set
}

/// The file with a font that has the character, if the system can tell.
fn asked(c: char) -> Option<PathBuf> {
    #[cfg(target_vendor = "apple")]
    let found = crate::apple::font_file(c);
    #[cfg(not(target_vendor = "apple"))]
    let found = { _ = c; None };
    found
}

fn walk(folder: &Path, depth: u32, out: &mut Vec<PathBuf>) {
    let Ok(list) = std::fs::read_dir(folder) else { return };
    for entry in list.flatten().take(MOST_FILES) {
        let path = entry.path();
        if out.len() >= MOST_FILES {
            return;
        }
        if path.is_dir() {
            if depth < 6 {
                walk(&path, depth + 1, out);
            }
        } else if path.extension().is_some_and(|e| ["ttf", "otf", "ttc", "otc"].iter().any(|x| e.eq_ignore_ascii_case(x))) {
            out.push(path);
        }
    }
}

/// Regular upright letters first.
fn rank(path: &Path) -> (bool, bool, bool) {
    let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("").to_lowercase();
    let odd = ["bold", "italic", "oblique", "light", "thin", "black", "medium", "mono", "condensed"].iter().any(|w| name.contains(w));
    (odd, !name.contains("sans"), name.contains("lastresort"))
}

impl Fonts {
    /// Without fonts. Enough for subtitles that are pictures, but no letters may be drawn.
    pub(crate) fn none() -> Self {
        let region = locale().and_then(|l| Region::named(&l.to_lowercase()));
        Self {
            entries: Vec::new(),
            places: HashMap::new(),
            absent: HashSet::new(),
            base: Vec::new(),
            chosen: HashMap::new(),
            drawn: HashMap::new(),
            bytes: 0,
            region: region.unwrap_or(Region::China),
            settled: false,
            language: None,
            found: None,
        }
    }

    pub fn system() -> Result<Self, String> {
        let mut fonts = Self::none();
        let mut own = Vec::new();
        own_folder().iter().for_each(|f| walk(f, 0, &mut own));
        own.sort_by_cached_key(|p| (rank(p), p.clone()));
        for path in own.into_iter().take(3).chain(FILES.iter().map(|p| place(p))) {
            if fonts.base.len() < 3 && let Some(id) = fonts.open(&path, 0) {
                fonts.base.push(id);
            }
        }
        if fonts.base.is_empty() {
            let found = asked('a').and_then(|path| fonts.open(&path, 0));
            fonts.base.extend(found);
        }
        if fonts.base.is_empty() {
            return Err("No font found. Install Noto Sans, DejaVu Sans or Liberation Sans.".into());
        }
        Ok(fonts)
    }

    /// The language of the text, such as `sv`, `jpn` or `zh-Hant`. Controls how the same characters
    /// look in different countries. If it is unknown, the text decides.
    pub fn language(&mut self, name: Option<&str>) {
        let name = name.unwrap_or("").to_lowercase();
        let main = name.split(['-', '_']).next().unwrap_or("");
        self.language = LANGUAGES.iter().find(|l| main == l.0 || main == l.1).map(|l| l.2);
        let region = Region::named(&name);
        self.settled = region.is_some();
        self.set_region(region);
    }

    pub fn region(&self) -> Region {
        self.region
    }

    fn set_region(&mut self, region: Option<Region>) {
        if let Some(region) = region.filter(|&r| r != self.region) {
            self.region = region;
            self.chosen.clear();
        }
    }

    /// The number of the font, if the file exists and can be read.
    fn open(&mut self, path: &Path, face: usize) -> Option<u16> {
        let id = self.entry(path, face);
        self.font(id).map(|_| id)
    }

    fn entry(&mut self, path: &Path, face: usize) -> u16 {
        if let Some(&id) = self.places.get(path).and_then(|faces| faces.iter().find(|f| f.0 == face)).map(|f| &f.1) {
            return id;
        }
        let id = self.entries.len() as u16;
        self.entries.push(Entry { path: path.into(), face, font: None });
        self.places.entry(path.into()).or_default().push((face, id));
        id
    }

    fn font(&mut self, id: u16) -> Option<Rc<Font>> {
        let entry = &mut self.entries[usize::from(id)];
        entry.font.get_or_insert_with(|| Font::open(entry.path.to_str()?, entry.face).map(Rc::new)).clone()
    }

    fn has(&mut self, id: u16, text: &[char]) -> bool {
        let Some(font) = self.font(id) else { return false };
        text.iter().all(|&c| font.glyph(c).is_some() || script::like(c).is_some_and(|c| font.glyph(c).is_some()))
    }

    fn try_file(&mut self, path: &str, face: usize, text: &[char]) -> Option<u16> {
        self.open(&place(path), face).filter(|&id| self.has(id, text))
    }

    /// The font that has the characters, and whether bold has to be made by hand.
    fn pick(&mut self, text: &[char], script: usize, bold: bool) -> (u16, bool) {
        let key = (text[0], bold);
        if let Some(&found) = self.chosen.get(&key)
            && (text.len() == 1 || self.has(found.0, text))
        {
            return found;
        }
        let id = self.search(text, script).or_else(|| if text.len() > 1 { self.search(&text[..1], script) } else { None });
        let id = id.unwrap_or(self.base[0]);
        let entry = &self.entries[usize::from(id)];
        let (path, face) = (entry.path.to_str().unwrap_or("").to_string(), entry.face);
        let known = DENSE.iter().chain(self.region.files()).find(|d| d.0 == path).map(|d| d.1.to_string());
        let name = if bold { known.or_else(|| bold_name(&path)) } else { None };
        let found = match name.and_then(|name| self.try_file(&name, face, text)) {
            Some(id) => (id, false),
            None => (id, bold),
        };
        self.chosen.entry(key).or_insert(found);
        found
    }

    fn search(&mut self, text: &[char], script: usize) -> Option<u16> {
        let Script { name, kind, .. } = SCRIPTS[script];
        if self.absent.contains(&text[0]) {
            return None;
        }
        let base = self.base.clone();
        let in_base = |fonts: &mut Self| base.iter().copied().find(|&id| fonts.has(id, text));
        // Latin, Greek and Cyrillic are in the regular font. The others have their own.
        if script < 3 && let Some(id) = in_base(self) {
            return Some(id);
        }
        if kind != Kind::Dense && !name.is_empty() && script >= 3 {
            for folder in NOTO {
                for family in ["NotoSans", "NotoSerif"] {
                    if let Some(id) = self.try_file(&format!("{folder}{family}{name}-Regular.ttf"), 0, text) {
                        return Some(id);
                    }
                }
            }
            if let Some(other) = OTHERS.iter().find(|o| o.0 == name) {
                for path in [format!("{MAC}{}", other.1), format!("{WINDOWS}{}", other.2)] {
                    if let Some(id) = self.try_file(&path, 0, text) {
                        return Some(id);
                    }
                }
            }
        }
        if kind == Kind::Dense || matches!(text[0], '\u{2e80}'..='\u{ffef}' | '\u{20000}'..='\u{3ffff}') {
            let region = self.region;
            let face = [Region::Japan, Region::Korea, Region::China, Region::Taiwan].iter().position(|&r| r == region);
            let others = [region, Region::China, Region::Japan, Region::Korea, Region::Taiwan];
            let all = DENSE.iter().map(|d| (d.0, face.unwrap_or(0)));
            let all: Vec<_> = all.chain(others.iter().flat_map(|r| r.files()).map(|f| (f.0, 0))).collect();
            if let Some(id) = all.iter().find_map(|&(path, face)| self.try_file(path, face, text)) {
                return Some(id);
            }
        }
        if let Some(id) = in_base(self) {
            return Some(id);
        }
        SYMBOLS
            .iter()
            .find_map(|path| self.try_file(path, 0, text))
            .or_else(|| asked(text[0]).and_then(|path| self.open(&path, 0)).filter(|&id| self.has(id, text)))
            .or_else(|| self.scan(text))
    }

    /// Searches all files on the computer. Only done when no known font has the character.
    fn scan(&mut self, text: &[char]) -> Option<u16> {
        let c = text[0];
        // For private characters and those that are never visible there is nothing to look for.
        if unicode::hidden(c) || matches!(c, '\u{e000}'..='\u{f8ff}' | '\u{f0000}'..) {
            return None;
        }
        let found = self.found.take().unwrap_or_else(|| self.survey());
        let has = |ranges: &[(u32, u32)]| {
            let n = ranges.partition_point(|r| r.0 <= c as u32);
            n > 0 && ranges[n - 1].1 >= c as u32
        };
        let best = found.iter().filter(|f| has(&f.1)).map(|f| f.0).find(|&id| {
            let loaded = self.entries[usize::from(id)].font.is_some();
            let ok = self.has(id, text);
            if !ok && !loaded {
                self.entries[usize::from(id)].font = None;
            }
            ok
        });
        self.found = Some(found);
        if best.is_none() && text.len() == 1 {
            self.absent.insert(c);
        }
        best
    }

    fn survey(&mut self) -> Vec<(u16, Vec<(u32, u32)>)> {
        let mut paths = Vec::new();
        folders().iter().for_each(|f| walk(f, 0, &mut paths));
        paths.sort_by_cached_key(|p| (rank(p), p.clone()));
        paths.dedup();
        paths.retain(|p| !rank(p).2);
        // Several at a time, since the text should not have to wait.
        let each = paths.len().div_ceil(8).max(1);
        let read = |paths: &[PathBuf]| paths.iter().map(|p| Font::ranges(p.to_str()?)).collect::<Vec<_>>();
        let ranges: Vec<_> = std::thread::scope(|scope| {
            let threads: Vec<_> = paths.chunks(each).map(|part| scope.spawn(move || read(part))).collect();
            threads.into_iter().flat_map(|t| t.join().unwrap_or_default()).collect()
        });
        let known = paths.into_iter().zip(ranges).filter_map(|(path, ranges)| Some((path, ranges?)));
        known.map(|(path, ranges)| (self.entry(&path, 0), ranges)).collect()
    }

    /// From the top edge to the baseline that the letters stand on.
    pub fn ascent(&self, size: f32) -> f32 {
        let first = self.entries[usize::from(self.base[0])].font.as_ref().and_then(Option::as_ref);
        first.map_or(size, |f| f.ascent * size / f.units)
    }

    pub fn glyph(&mut self, c: char, size: f32) -> Rc<Glyph> {
        self.styled(c, size, Face::default(), 0.0)
    }

    /// A single character with style, expanded by `grow` pixels in all directions.
    pub fn styled(&mut self, c: char, size: f32, face: Face, grow: f32) -> Rc<Glyph> {
        let (font, fake) = self.pick(&[c], script::script_of(c).unwrap_or(0), face.bold);
        let glyph = self.font(font).and_then(|f| f.glyph(c).or_else(|| f.glyph(script::like(c)?))).unwrap_or(0);
        self.piece(&Piece { font, glyph, fake, fine: false, x: 0.0, y: 0.0 }, size, face, grow, 0.0).0
    }

    /// The finished glyph, and how many whole pixels it should be moved when
    /// the pen is at `at`.
    pub fn piece(&mut self, piece: &Piece, size: f32, face: Face, grow: f32, at: f32) -> (Rc<Glyph>, i32) {
        let at = at + piece.x;
        let quarters = if piece.fine { (at * 4.0).round() } else { at.round() * 4.0 };
        let whole = (quarters / 4.0).floor();
        let right = (quarters - whole * 4.0) as u8;
        (self.drawn(piece, size, face, grow, right), whole as i32)
    }

    fn drawn(&mut self, piece: &Piece, size: f32, face: Face, grow: f32, right: u8) -> Rc<Glyph> {
        let Piece { font, glyph, fake, .. } = *piece;
        let key = Key { font, glyph, size: (size * 4.0) as u32, italic: face.italic, fake, grow: (grow * 4.0) as u32, right };
        if let Some(glyph) = self.drawn.get(&key) {
            return glyph.clone();
        }
        let done = if key.grow > 0 {
            self.drawn(piece, size, face, 0.0, right).grown(grow)
        } else {
            let lean = if face.italic { 0.2 } else { 0.0 };
            let draw = |f: Rc<Font>| f.draw(glyph, size, lean, f32::from(right) / 4.0);
            let plain = self.font(font).map(draw).unwrap_or(Glyph { left: 0, top: 0, width: 0, cover: Vec::new(), advance: 0.0 });
            if fake { plain.grown(size / 40.0) } else { plain }
        };
        if self.bytes > MOST_BYTES || self.drawn.len() > 8000 {
            self.drawn.clear();
            self.bytes = 0;
        }
        self.bytes += done.cover.len();
        let done = Rc::new(done);
        self.drawn.insert(key, done.clone());
        done
    }

    /// Lays out a line: the right glyph for each character, in reading order. The glyphs are
    /// appended to `pieces`. With `order` the text is already in the order it should
    /// appear, from the left or from the top. Also returns the direction of the line.
    pub fn line(&mut self, text: &[char], parts: &[Part], order: Option<Flow>, pieces: &mut Vec<Piece>) -> (u8, Vec<Cluster>) {
        if !self.settled {
            self.set_region(Region::seen(text));
        }
        let (whole, levels) = if order.is_some() { (0, vec![0; text.len()]) } else { bidi::levels(text) };
        let forms = script::forms(text);
        let mut clusters = Vec::with_capacity(text.len());
        // Punctuation and spaces belong to the script before, or the one that follows.
        let mut script = text.iter().find_map(|&c| script::script_of(c)).unwrap_or(0);
        // Start, part, level, script, font and synthetic bold.
        let mut run: Option<(usize, usize, u8, usize, (u16, bool))> = None;
        let (mut n, mut part) = (0, 0);
        while n < text.len() {
            while parts.get(part).is_some_and(|p| p.end <= n) {
                part += 1;
            }
            let Some(&Part { end, face, .. }) = parts.get(part) else { break };
            let size = 1 + text[n + 1..end.max(n + 1)].iter().take_while(|&&c| script::follows(c)).count();
            let own = script::script_of(text[n]);
            script = own.unwrap_or(script);
            let marks: Vec<char> = text[n..n + size].iter().copied().filter(|&c| !unicode::hidden(c) || c == text[n]).collect();
            let old = run.filter(|r| r.1 == part && r.3 == script);
            let stays = old.filter(|r| own.is_none() && (unicode::hidden(text[n]) || self.has(r.4.0, &marks)));
            let font = match stays {
                Some(r) => r.4,
                None => self.pick(&marks, script, face.bold),
            };
            let new = (n, part, levels[n], script, font);
            match run {
                Some(r) if (r.1, r.2, r.3, r.4) == (new.1, new.2, new.3, new.4) => {}
                Some(r) => {
                    self.run(text, &forms, r.0..n, (r.2, order), r.3, r.4, parts[r.1], pieces, &mut clusters);
                    run = Some(new);
                }
                None => run = Some(new),
            }
            n += size;
        }
        if let Some(r) = run {
            self.run(text, &forms, r.0..n, (r.2, order), r.3, r.4, parts[r.1], pieces, &mut clusters);
        }
        (whole, clusters)
    }

    #[allow(clippy::too_many_arguments)]
    fn run(
        &mut self,
        text: &[char],
        forms: &[u32],
        range: Range<usize>,
        (level, order): (u8, Option<Flow>),
        script: usize,
        (font, fake): (u16, bool),
        part: Part,
        pieces: &mut Vec<Piece>,
        clusters: &mut Vec<Cluster>,
    ) {
        let Some(file) = self.font(font) else { return };
        let rtl = level & 1 == 1;
        let flow = order.unwrap_or(if rtl { Flow::Left } else { Flow::Right });
        let items = script::shape(&file, &text[range.clone()], &forms[range.clone()], script, self.language, flow);
        let scale = part.size / file.units;
        let fine = !matches!(SCRIPTS[script].kind, Kind::Plain | Kind::Dense | Kind::Thai);
        let first = clusters.len();
        for group in items.chunk_by(|a, b| a.cluster == b.cluster) {
            let from = pieces.len();
            let mut pen = 0;
            for item in group {
                let (x, y) = ((pen + item.x) as f32 * scale, item.y as f32 * scale);
                pieces.push(Piece { font, glyph: item.glyph, fake, fine, x, y });
                pen += item.advance;
            }
            let start = range.start + group[0].cluster as usize;
            clusters.push(Cluster { text: start..start, pieces: (from, pieces.len()), advance: pen as f32 * scale, level });
        }
        if rtl {
            clusters[first..].reverse();
        }
        let count = clusters.len();
        for n in first..count {
            clusters[n].text.end = if n + 1 < count { clusters[n + 1].text.start } else { range.end };
        }
    }

    pub fn width(&mut self, text: &str, size: f32) -> f32 {
        let text: Vec<char> = text.chars().filter(|c| !c.is_control()).collect();
        let part = Part { end: text.len(), size, face: Face::default() };
        self.line(&text, &[part], None, &mut Vec::new()).1.iter().map(|c| c.advance).sum()
    }

    /// Shortens with an ellipsis if the text does not fit.
    pub fn fit(&mut self, text: &str, size: f32, most: f32) -> String {
        let chars: Vec<char> = text.chars().filter(|c| !c.is_control()).collect();
        let part = Part { end: chars.len(), size, face: Face::default() };
        let clusters = self.line(&chars, &[part], None, &mut Vec::new()).1;
        let dots = self.width("…", size);
        let (mut used, mut keep) = (0.0, 0);
        for cluster in &clusters {
            used += cluster.advance;
            if used + dots <= most {
                keep = cluster.text.end;
            }
            if used > most {
                let kept: String = chars[..keep].iter().collect();
                return format!("{}…", kept.trim_end());
            }
        }
        text.into()
    }
}
