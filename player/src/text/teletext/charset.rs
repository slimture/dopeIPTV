//! The character tables (EN 300 706, chapter 15). Read from the pictures in the
//! standard. Arabic is missing, as is G3 with lines and round shapes.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Alphabet {
    Latin,
    Serbian,
    Russian,
    Ukrainian,
    Greek,
    Hebrew,
}

/// The characters a page uses: an alphabet, its supplement and the country's 13 own.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Charset {
    pub g0: Alphabet,
    pub g2: Alphabet,
    national: Option<&'static str>,
}

/// The positions where each country has its own characters.
const NATIONAL: [u8; 13] = [0x23, 0x24, 0x40, 0x5b, 0x5c, 0x5d, 0x5e, 0x5f, 0x60, 0x7b, 0x7c, 0x7d, 0x7e];

const CZECH: &str = "#ůčťžýířéáěúš";
const ENGLISH: &str = "£$@←½→↑#—¼‖¾÷";
const ESTONIAN: &str = "#õŠÄÖŽÜÕšäöžü";
const FRENCH: &str = "éïàëêùî#èâôûç";
const GERMAN: &str = "#$§ÄÖÜ^_°äöüß";
const ITALIAN: &str = "£$é°ç→↑#ùàòèì";
const LETTISH: &str = "#$ŠėęŽčūšąųžį";
const POLISH: &str = "#ńąŻŚŁćóężśłź";
const PORTUGUESE: &str = "ç$¡áéíóú¿üñèà";
const RUMANIAN: &str = "#¤ŢÂŞĂÎıţâşăî";
const SERBIAN: &str = "#ËČĆŽĐŠëčćžđš";
const SWEDISH: &str = "#¤ÉÄÖÅÜ_éäöåü";
const TURKISH: &str = "₺ğİŞÖÇÜĞışöçü";

/// Columns 4 to 7, from 0x40 to 0x7f.
const SERBIAN_G0: &str = "ЧАБЦДЕФГХИЈКЛМНОПЌРСТУВЃЉЊЗЋЖЂШЏчабцдефгхијклмнопќрстувѓљњзћжђш■";
const RUSSIAN_G0: &str = "ЮАБЦДЕФГХИЙКЛМНОПЯРСТУЖВЬЪЗШЭЩЧЫюабцдефгхийклмнопярстужвьъзшэщч■";
const UKRAINIAN_G0: &str = "ЮАБЦДЕФГХИЙКЛМНОПЯРСТУЖВЬІЗШЄЩЧЇюабцдефгхийклмнопярстужвьізшєщч■";
const GREEK_G0: &str = "ΐΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡ΄ΣΤΥΦΧΨΩΪΫάέήίΰαβγδεζηθικλμνξοπρςστυφχψωϊϋόύώ■";
const HEBREW_G0: &str = "@ABCDEFGHIJKLMNOPQRSTUVWXYZ←½→↑#אבגדהוזחטיךכלםמןנסעףפץצקרשת₪‖¾÷■";

/// From 0x20 to 0x7f. Column 4 is the accents by themselves.
const LATIN_G2: &str = " ¡¢£$¥#§¤‘“«←↑→↓°±²³×µ¶·÷’”»¼½¾¿ `´ˆ˜¯˘˙¨.˚¸_˝˛ˇ―¹®©™♪€‰α   ⅛⅜⅝⅞\
    ΩÆĐªĦ ĲĿŁØŒºÞŦŊŉĸæđðħıĳŀłøœßþŧŋ■";
const CYRILLIC_G2: &str = " ¡¢£$¥ § ‘“«←↑→↓°±²³×µ¶·÷’”»¼½¾¿ `´ˆ˜¯˘˙¨.˚¸_˝˛ˇ―¹®©™♪€‰αŁłß⅛⅜⅝⅞\
    DEFGIJKLNQRSUVWZdefgijklnqrsuvwz";
const GREEK_G2: &str = " ab£ehi§:‘“k←↑→↓°±²³xmnp÷’”t¼½¾x `´ˆ˜¯˘˙¨.˚¸_˝˛ˇ?¹®©™♪€‰αΊΎΏ⅛⅜⅝⅞\
    CDFGJLQRSUVWYZΆΉcdfgjlqrsuvwyzΈ■";

/// The accents in column 4, as characters to put on top.
const MARKS: &str = "\0\u{300}\u{301}\u{302}\u{303}\u{304}\u{306}\u{307}\u{308}\u{323}\u{30a}\u{327}\u{332}\u{30b}\u{328}\u{30c}";

/// Letter and the same letter with an accent, in pairs. Taken from Unicode.
const COMPOSED: [&str; 16] = [
    "",
    "AÀEÈIÌNǸOÒUÙWẀYỲaàeèiìnǹoòuùwẁyỳ",
    "AÁCĆEÉGǴIÍKḰLĹMḾNŃOÓPṔRŔSŚUÚWẂYÝZŹaácćeégǵiíkḱlĺmḿnńoópṕrŕsśuúwẃyýzź",
    "AÂCĈEÊGĜHĤIÎJĴOÔSŜUÛWŴYŶZẐaâcĉeêgĝhĥiîjĵoôsŝuûwŵyŷzẑ",
    "AÃEẼIĨNÑOÕUŨVṼYỸaãeẽiĩnñoõuũvṽyỹ",
    "AĀEĒGḠIĪOŌUŪYȲaāeēgḡiīoōuūyȳ",
    "AĂEĔGĞIĬOŎUŬaăeĕgğiĭoŏuŭ",
    "AȦBḂCĊDḊEĖFḞGĠHḢIİMṀNṄOȮPṖRṘSṠTṪWẆXẊYẎZŻaȧbḃcċdḋeėfḟgġhḣmṁnṅoȯpṗrṙsṡtṫwẇxẋyẏzż",
    "AÄEËHḦIÏOÖUÜWẄXẌYŸaäeëhḧiïoötẗuüwẅxẍyÿ",
    "AẠBḄDḌEẸHḤIỊKḲLḶMṂNṆOỌRṚSṢTṬUỤVṾWẈYỴZẒaạbḅdḍeẹhḥiịkḳlḷmṃnṇoọrṛsṣtṭuụvṿwẉyỵzẓ",
    "AÅUŮaåuůwẘyẙ",
    "CÇDḐEȨGĢHḨKĶLĻNŅRŖSŞTŢcçdḑeȩgģhḩkķlļnņrŗsştţ",
    "",
    "OŐUŰoőuű",
    "AĄEĘIĮOǪUŲaąeęiįoǫuų",
    "AǍCČDĎEĚGǦHȞIǏKǨLĽNŇOǑRŘSŠTŤUǓZŽaǎcčdďeěgǧhȟiǐjǰkǩlľnňoǒrřsštťuǔzž",
];

impl Charset {
    /// Tables 32 and 33. Bits 4 to 7 are the group, and bits 1 to 3 are the page's C12 to C14.
    pub fn new(group: u8, option: u8) -> Option<Self> {
        let latin = |national| Some(Self { g0: Alphabet::Latin, g2: Alphabet::Latin, national: Some(national) });
        let other = |g0, g2| Some(Self { g0, g2, national: None });
        match (group, option) {
            (0 | 2, 0) | (8, 0) => latin(ENGLISH),
            (1, 0) => latin(POLISH),
            (0..=2 | 4, 1) => latin(GERMAN),
            (0..=2, 2) => latin(SWEDISH),
            (0..=2, 3) => latin(ITALIAN),
            (0..=2 | 8, 4) => latin(FRENCH),
            (0 | 2, 5) => latin(PORTUGUESE),
            (0 | 1 | 4, 6) => latin(CZECH),
            (2 | 6, 6) => latin(TURKISH),
            (3, 5) => latin(SERBIAN),
            (3, 7) => latin(RUMANIAN),
            (4, 0) => other(Alphabet::Serbian, Alphabet::Russian),
            (4, 2) => latin(ESTONIAN),
            (4, 3) => latin(LETTISH),
            (4, 4) => other(Alphabet::Russian, Alphabet::Russian),
            (4, 5) => other(Alphabet::Ukrainian, Alphabet::Russian),
            (6, 7) => other(Alphabet::Greek, Alphabet::Greek),
            (10, 5) => other(Alphabet::Hebrew, Alphabet::Latin),
            _ => None,
        }
    }

    /// The group that usually applies in a country, when the broadcast says nothing.
    pub fn group(language: Option<&str>) -> u8 {
        match language.unwrap_or("") {
            "pol" => 1,
            "tur" => 2,
            "srp" | "scc" | "hrv" | "scr" | "slv" | "bos" | "rum" | "ron" => 3,
            "est" | "lav" | "lit" | "rus" | "ukr" | "bul" | "bel" | "mac" | "mkd" => 4,
            "gre" | "ell" => 6,
            "heb" => 10,
            _ => 0,
        }
    }

    /// A character on the page. `national` is false when it comes from packet 26.
    pub fn g0(&self, code: u8, national: bool) -> char {
        let at = usize::from(code - 0x20);
        if let (true, Some(own)) = (national, self.national)
            && let Some(at) = NATIONAL.iter().position(|&n| n == code)
        {
            return pick(own, at);
        }
        let upper = |table: &str| (code >= 0x40).then(|| pick(table, at - 0x20));
        let special = match (self.g0, code) {
            (Alphabet::Latin, 0x24) => Some('¤'),
            (Alphabet::Latin, 0x7c) => Some('¦'),
            (Alphabet::Latin, 0x7f) => Some('■'),
            (Alphabet::Russian, 0x26) => Some('ы'),
            (Alphabet::Ukrainian, 0x26) => Some('ї'),
            (Alphabet::Greek, 0x3c) => Some('«'),
            (Alphabet::Greek, 0x3e) => Some('»'),
            (Alphabet::Hebrew, 0x23) => Some('£'),
            (Alphabet::Latin, _) => None,
            (Alphabet::Serbian, _) => upper(SERBIAN_G0),
            (Alphabet::Russian, _) => upper(RUSSIAN_G0),
            (Alphabet::Ukrainian, _) => upper(UKRAINIAN_G0),
            (Alphabet::Greek, _) => upper(GREEK_G0),
            (Alphabet::Hebrew, _) => upper(HEBREW_G0),
        };
        special.unwrap_or(char::from(code))
    }

    pub fn g2(&self, code: u8) -> char {
        let table = match self.g2 {
            Alphabet::Latin | Alphabet::Hebrew => LATIN_G2,
            Alphabet::Greek => GREEK_G2,
            _ => CYRILLIC_G2,
        };
        pick(table, usize::from(code - 0x20))
    }
}

fn pick(table: &str, at: usize) -> char {
    table.chars().nth(at).unwrap_or(' ')
}

/// A letter with accent `mark`, 1 to 15. If it does not exist precomposed the
/// accent comes as a character of its own after it.
pub fn compose(base: char, mark: u8) -> (char, Option<char>) {
    let mut table = COMPOSED[usize::from(mark)].chars();
    while let (Some(plain), Some(done)) = (table.next(), table.next()) {
        if plain == base {
            return (done, None);
        }
    }
    let alone = base == ' ' || mark == 0;
    (base, (!alone).then(|| pick(MARKS, mark.into())))
}

/// Six cells, in pairs from the top, in what Unicode has for old displays.
pub fn mosaic(code: u8) -> char {
    let pattern = u32::from(code & 0x1f | code >> 1 & 0x20);
    match pattern {
        0 => ' ',
        21 => '▌',
        42 => '▐',
        63 => '█',
        n => char::from_u32(0x1fb00 + n - 1 - u32::from(n > 21) - u32::from(n > 42)).unwrap_or(' '),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tabellerna_ar_fulla() {
        for table in [LATIN_G2, CYRILLIC_G2, GREEK_G2] {
            assert_eq!(table.chars().count(), 96);
        }
        for table in [SERBIAN_G0, RUSSIAN_G0, UKRAINIAN_G0, GREEK_G0, HEBREW_G0] {
            assert_eq!(table.chars().count(), 64);
        }
        for group in 0..16 {
            for option in 0..8 {
                if let Some(own) = Charset::new(group, option).and_then(|c| c.national) {
                    assert_eq!(own.chars().count(), 13, "{group} {option}");
                }
            }
        }
        assert_eq!((mosaic(0x21), mosaic(0x7f), mosaic(0x20), mosaic(0x35)), ('\u{1fb00}', '█', ' ', '▌'));
        assert_eq!(compose('e', 2), ('é', None));
        assert_eq!(compose('x', 2), ('x', Some('\u{301}')));
        assert_eq!(compose(' ', 2), (' ', None));
    }
}
