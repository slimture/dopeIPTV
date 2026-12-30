//! The character encoding in text files.
use crate::player::tracks::same_language;

/// 0x80 to 0xff in each encoding, 128 characters each. From Unicode's tables.
#[rustfmt::skip]
const TABLES: &[(&str, &str)] = &[
    ("windows-1250", "€\u{fffd}‚\u{fffd}„…†‡\u{fffd}‰Š‹ŚŤŽŹ\u{fffd}‘’“”•–—\u{fffd}™š›śťžź\u{a0}ˇ˘Ł¤Ą¦§¨©Ş«¬\u{ad}®Ż°±˛ł´µ¶·¸ąş»Ľ˝ľżŔÁÂĂÄĹĆÇČÉĘËĚÍÎĎĐŃŇÓÔŐÖ×ŘŮÚŰÜÝŢßŕáâăäĺćçčéęëěíîďđńňóôőö÷řůúűüýţ˙"),
    ("windows-1251", "ЂЃ‚ѓ„…†‡€‰Љ‹ЊЌЋЏђ‘’“”•–—\u{fffd}™љ›њќћџ\u{a0}ЎўЈ¤Ґ¦§Ё©Є«¬\u{ad}®Ї°±Ііґµ¶·ё№є»јЅѕїАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯабвгдежзийклмнопрстуфхцчшщъыьэюя"),
    ("windows-1252", "€\u{81}‚ƒ„…†‡ˆ‰Š‹Œ\u{8d}Ž\u{8f}\u{90}‘’“”•–—˜™š›œ\u{9d}žŸ\u{a0}¡¢£¤¥¦§¨©ª«¬\u{ad}®¯°±²³´µ¶·¸¹º»¼½¾¿ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖ×ØÙÚÛÜÝÞßàáâãäåæçèéêëìíîïðñòóôõö÷øùúûüýþÿ"),
    ("windows-1253", "€\u{fffd}‚ƒ„…†‡\u{fffd}‰\u{fffd}‹\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}‘’“”•–—\u{fffd}™\u{fffd}›\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{a0}΅Ά£¤¥¦§¨©\u{fffd}«¬\u{ad}®―°±²³΄µ¶·ΈΉΊ»Ό½ΎΏΐΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡ\u{fffd}ΣΤΥΦΧΨΩΪΫάέήίΰαβγδεζηθικλμνξοπρςστυφχψωϊϋόύώ\u{fffd}"),
    ("windows-1254", "€\u{fffd}‚ƒ„…†‡ˆ‰Š‹Œ\u{fffd}\u{fffd}\u{fffd}\u{fffd}‘’“”•–—˜™š›œ\u{fffd}\u{fffd}Ÿ\u{a0}¡¢£¤¥¦§¨©ª«¬\u{ad}®¯°±²³´µ¶·¸¹º»¼½¾¿ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏĞÑÒÓÔÕÖ×ØÙÚÛÜİŞßàáâãäåæçèéêëìíîïğñòóôõö÷øùúûüışÿ"),
    ("windows-1255", "€\u{fffd}‚ƒ„…†‡ˆ‰\u{fffd}‹\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}‘’“”•–—˜™\u{fffd}›\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{a0}¡¢£\u{20aa}¥¦§¨©×«¬\u{ad}®¯°±²³´µ¶·¸¹÷»¼½¾¿\u{5b0}\u{5b1}\u{5b2}\u{5b3}\u{5b4}\u{5b5}\u{5b6}\u{5b7}\u{5b8}\u{5b9}\u{fffd}\u{5bb}\u{5bc}\u{5bd}\u{5be}\u{5bf}\u{5c0}\u{5c1}\u{5c2}\u{5c3}װױײ׳״\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}אבגדהוזחטיךכלםמןנסעףפץצקרשת\u{fffd}\u{fffd}\u{200e}\u{200f}\u{fffd}"),
    ("windows-1256", "€پ‚ƒ„…†‡ˆ‰ٹ‹Œچژڈگ‘’“”•–—ک™ڑ›œ\u{200c}\u{200d}ں\u{a0}،¢£¤¥¦§¨©ھ«¬\u{ad}®¯°±²³´µ¶·¸¹؛»¼½¾؟ہءآأؤإئابةتثجحخدذرزسشصض×طظعغـفقكàلâمنهوçèéêëىيîï\u{64b}\u{64c}\u{64d}\u{64e}ô\u{64f}\u{650}÷\u{651}ù\u{652}ûü\u{200e}\u{200f}ے"),
    ("windows-1257", "€\u{fffd}‚\u{fffd}„…†‡\u{fffd}‰\u{fffd}‹\u{fffd}¨ˇ¸\u{fffd}‘’“”•–—\u{fffd}™\u{fffd}›\u{fffd}¯˛\u{fffd}\u{a0}\u{fffd}¢£¤\u{fffd}¦§Ø©Ŗ«¬\u{ad}®Æ°±²³´µ¶·ø¹ŗ»¼½¾æĄĮĀĆÄÅĘĒČÉŹĖĢĶĪĻŠŃŅÓŌÕÖ×ŲŁŚŪÜŻŽßąįāćäåęēčéźėģķīļšńņóōõö÷ųłśūüżž˙"),
    ("windows-1258", "€\u{fffd}‚ƒ„…†‡ˆ‰\u{fffd}‹Œ\u{fffd}\u{fffd}\u{fffd}\u{fffd}‘’“”•–—˜™\u{fffd}›œ\u{fffd}\u{fffd}Ÿ\u{a0}¡¢£¤¥¦§¨©ª«¬\u{ad}®¯°±²³´µ¶·¸¹º»¼½¾¿ÀÁÂĂÄÅÆÇÈÉÊË\u{300}ÍÎÏĐÑ\u{309}ÓÔƠÖ×ØÙÚÛÜƯ\u{303}ßàáâăäåæçèéêë\u{301}íîïđñ\u{323}óôơö÷øùúûüư₫ÿ"),
    ("windows-874", "€\u{fffd}\u{fffd}\u{fffd}\u{fffd}…\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}‘’“”•–—\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{a0}กขฃคฅฆงจฉชซฌญฎฏฐฑฒณดตถทธนบปผฝพฟภมยรฤลฦวศษสหฬอฮฯ\u{e30}\u{e31}\u{e32}\u{e33}\u{e34}\u{e35}\u{e36}\u{e37}\u{e38}\u{e39}\u{e3a}\u{fffd}\u{fffd}\u{fffd}\u{fffd}\u{e3f}\u{e40}\u{e41}\u{e42}\u{e43}\u{e44}\u{e45}\u{e46}\u{e47}\u{e48}\u{e49}\u{e4a}\u{e4b}\u{e4c}\u{e4d}\u{e4e}๏๐๑๒๓๔๕๖๗๘๙๚๛\u{fffd}\u{fffd}\u{fffd}\u{fffd}"),
    ("iso-8859-2", "\u{80}\u{81}\u{82}\u{83}\u{84}\u{85}\u{86}\u{87}\u{88}\u{89}\u{8a}\u{8b}\u{8c}\u{8d}\u{8e}\u{8f}\u{90}\u{91}\u{92}\u{93}\u{94}\u{95}\u{96}\u{97}\u{98}\u{99}\u{9a}\u{9b}\u{9c}\u{9d}\u{9e}\u{9f}\u{a0}Ą˘Ł¤ĽŚ§¨ŠŞŤŹ\u{ad}ŽŻ°ą˛ł´ľśˇ¸šşťź˝žżŔÁÂĂÄĹĆÇČÉĘËĚÍÎĎĐŃŇÓÔŐÖ×ŘŮÚŰÜÝŢßŕáâăäĺćçčéęëěíîďđńňóôőö÷řůúűüýţ˙"),
    ("koi8-r", "─│┌┐└┘├┤┬┴┼▀▄█▌▐░▒▓⌠■∙√≈≤≥\u{a0}⌡°²·÷═║╒ё╓╔╕╖╗╘╙╚╛╜╝╞╟╠╡Ё╢╣╤╥╦╧╨╩╪╫╬©юабцдефгхийклмнопярстужвьызшэщчъЮАБЦДЕФГХИЙКЛМНОПЯРСТУЖВЬЫЗШЭЩЧЪ"),
];

/// Languages usually written in an encoding other than the Western European one.
const HABITS: &[(&str, &[&str])] = &[
    ("windows-1250", &["pl", "cs", "sk", "hu", "sl", "hr", "bs", "ro", "sq"]),
    ("windows-1251", &["ru", "uk", "bg", "mk", "sr", "be", "kk"]),
    ("windows-1253", &["el"]),
    ("windows-1254", &["tr", "az"]),
    ("windows-1255", &["he", "yi"]),
    ("windows-1256", &["ar", "fa", "ur"]),
    ("windows-1257", &["et", "lv", "lt"]),
    ("windows-1258", &["vi"]),
    ("windows-874", &["th"]),
];

/// The most common letters in languages that use almost only the upper half.
const COMMON: &[(&str, &str)] = &[
    ("windows-1251", "оеаинтсрвлк"),
    ("koi8-r", "оеаинтсрвлк"),
    ("windows-1253", "αοιετσνηυρκ"),
    ("windows-1255", "יוהלאתרבמשנ"),
    ("windows-1256", "اليونمرتبةد"),
    ("windows-874", "านรอกเงมยลว"),
];

/// A mark at the beginning decides. Otherwise UTF-8 if that works, and finally Windows-1252.
/// Line breaks always become `\n`.
pub fn to_text(data: &[u8]) -> String {
    clean(marked(data).unwrap_or_else(|| table(data, "windows-1252").unwrap_or_default()))
}

/// Like `to_text`, but for a file where someone has said which encoding or which language it has.
/// Without an answer the letters are used to guess. If the file itself says what it is, that applies.
pub fn to_text_as(data: &[u8], charset: Option<&str>, language: Option<&str>) -> String {
    if let Some(text) = marked(data) {
        return clean(text);
    }
    let known = charset.and_then(|c| table(data, &c.trim().to_ascii_lowercase()));
    let habit = || HABITS.iter().find(|h| language.is_some_and(|l| h.1.iter().any(|h| same_language(h, l)))).map(|h| h.0);
    let guess = || guess(data).or_else(habit).or_else(|| (language.is_none() && central(data)).then_some("windows-1250")).unwrap_or("windows-1252");
    clean(known.or_else(|| table(data, guess())).unwrap_or_default())
}

/// Do we know the encoding? The names are as on the web, for example `windows-1251`.
pub fn is_known(charset: &str) -> bool {
    table(&[], &charset.trim().to_ascii_lowercase()).is_some()
}

/// Unicode in some form.
fn marked(data: &[u8]) -> Option<String> {
    match data {
        [0xef, 0xbb, 0xbf, rest @ ..] => return Some(String::from_utf8_lossy(rest).into_owned()),
        [0xff, 0xfe, rest @ ..] => return Some(wide(rest, u16::from_le_bytes)),
        [0xfe, 0xff, rest @ ..] => return Some(wide(rest, u16::from_be_bytes)),
        _ => {}
    }
    // UTF-16 without a mark: digits and line breaks have a zero in one half.
    let head = &data[..data.len().min(4096) & !1];
    let zeros = |from: usize| head.iter().skip(from).step_by(2).filter(|&&b| b == 0).count();
    let (even, odd, half) = (zeros(0), zeros(1), head.len() / 2);
    if odd * 5 > half && even * 20 < odd {
        return Some(wide(data, u16::from_le_bytes));
    }
    if even * 5 > half && odd * 20 < even {
        return Some(wide(data, u16::from_be_bytes));
    }
    match std::str::from_utf8(data) {
        Ok(text) => Some(text.into()),
        // Cut off in the middle of the last character it is still UTF-8.
        Err(e) if e.error_len().is_none() && data[..e.valid_up_to()].iter().any(|&b| b >= 0x80) => {
            Some(String::from_utf8_lossy(data).into_owned())
        }
        Err(_) => None,
    }
}

fn clean(text: String) -> String {
    if text.contains(['\r', '\0']) { text.replace("\r\n", "\n").replace('\r', "\n").replace('\0', "") } else { text }
}

fn table(data: &[u8], name: &str) -> Option<String> {
    let name = match name {
        "utf-8" | "utf8" => return Some(String::from_utf8_lossy(data).into_owned()),
        "iso-8859-1" | "latin1" | "iso-8859-15" | "ascii" | "us-ascii" => "windows-1252",
        "iso-8859-7" => "windows-1253",
        "iso-8859-9" => "windows-1254",
        "iso-8859-8" | "iso-8859-8-i" => "windows-1255",
        "tis-620" | "iso-8859-11" => "windows-874",
        other => other,
    };
    let name = name.strip_prefix("cp").map_or_else(|| name.to_string(), |n| format!("windows-{n}"));
    let upper: Vec<char> = TABLES.iter().find(|t| t.0 == name)?.1.chars().collect();
    let read = |&b: &u8| if b < 0x80 { char::from(b) } else { upper.get(usize::from(b - 0x80)).copied().unwrap_or('\u{fffd}') };
    Some(data.iter().map(read).collect())
}

/// If almost all letters are in the upper half it is another alphabet, and the one
/// that gives the most common letters is the most likely.
fn guess(data: &[u8]) -> Option<&'static str> {
    let data = &data[..data.len().min(64 << 10)];
    let high = data.iter().filter(|&&b| b >= 0xa0).count();
    let low = data.iter().filter(|b| b.is_ascii_alphabetic()).count();
    if high < 4 || high < low * 2 {
        return None;
    }
    let score = |(name, common): &(&str, &str)| {
        table(data, name).unwrap_or_default().chars().filter(|c| common.contains(*c)).count()
    };
    COMMON.iter().map(|c| (score(c), c.0)).max_by_key(|s| s.0).filter(|s| s.0 * 5 > high * 2).map(|s| s.1)
}

/// Is it windows-1250 rather than windows-1252? Only what no Western European language
/// writes counts, and at the slightest doubt the answer is no.
fn central(data: &[u8]) -> bool {
    let data = &data[..data.len().min(64 << 10)];
    let count = |bytes: &[u8]| data.iter().filter(|b| bytes.contains(b)).count();
    let letter = |b: u8| b.is_ascii_alphabetic() || b >= 0xc0 && b != 0xd7 && b != 0xf7;
    // Characters like ³, ¹, ¿ and £ in the middle of a word: ł, ą, ż and Ł in Polish, ş in Romanian, ľ in
    // Slovak.
    let signs = [0x8d, 0x8f, 0x9d, 0x9f, 0xa3, 0xa5, 0xaf, 0xb3, 0xb9, 0xba, 0xbe, 0xbf];
    // Ť, Ź and ť do not exist at all in 1252, so there one letter after is enough.
    let unused = [0x8d, 0x8f, 0x9d];
    let inside = data.windows(3).filter(|w| signs.contains(&w[1]) && (letter(w[0]) || unused.contains(&w[1])) && letter(w[2])).count();
    if inside >= 2 && inside * 20 >= count(&(0xc0..=0xff).collect::<Vec<u8>>()) {
        return true;
    }
    // š and ž together with è, which is č: Czech and the languages to the south. French has è, but also à.
    let (hooks, grave) = (count(&[0x9a, 0x9e]), count(&[0xe8, 0xc8]));
    if hooks >= 2 && grave >= 2 && hooks * 2 >= grave && count(&[0xe0]) * 4 < grave {
        return true;
    }
    // ø together with ì is ř and ě in Czech. Where ø belongs there is å or æ.
    if count(&[0xf8]) >= 2 && count(&[0xec]) >= 2 && count(&[0xe5, 0xe6]) == 0 {
        return true;
    }
    // õ and û are ő and ű in Hungarian. Portuguese also has ã, and Estonian ä.
    count(&[0xf5]) >= 2 && count(&[0xfb]) >= 1 && count(&[0xe3, 0xe4, 0xe7]) == 0
}

fn wide(data: &[u8], read: fn([u8; 2]) -> u16) -> String {
    let units = data.chunks_exact(2).map(|b| read([b[0], b[1]]));
    char::decode_utf16(units).map(|c| c.unwrap_or(char::REPLACEMENT_CHARACTER)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kodningar() {
        let want = "Åäö – ”hej” €\n𝄞";
        let wide = |f: fn(u16) -> [u8; 2]| -> Vec<u8> { want.encode_utf16().flat_map(f).collect() };
        assert_eq!(to_text(want.as_bytes()), want);
        assert_eq!(to_text(&[b"\xef\xbb\xbf", want.as_bytes()].concat()), want);
        assert_eq!(to_text(&[vec![0xff, 0xfe], wide(u16::to_le_bytes)].concat()), want);
        assert_eq!(to_text(&[vec![0xfe, 0xff], wide(u16::to_be_bytes)].concat()), want);
        assert_eq!(to_text(b"\xc5\xe4\xf6 \x96 \x94hej\x94 \x80\r\nx\ry"), "Åäö – ”hej” €\nx\ny");
        // Half a character at the end must not make anything fail.
        assert_eq!(to_text(&[0xff, 0xfe, 0x41, 0, 0x42]), "A");
        assert_eq!(to_text(&[0xff, 0xfe, 0x00, 0xd8]), "\u{fffd}");
    }

    #[test]
    fn varje_tabell_har_128_tecken() {
        for (name, table) in TABLES {
            assert_eq!(table.chars().count(), 128, "{name}");
            assert!(is_known(name) && HABITS.iter().chain(HABITS).all(|h| is_known(h.0)));
        }
        assert!(is_known("CP1251") && is_known(" latin1 ") && !is_known("gb18030"));
    }

    fn packed(text: &str, name: &str) -> Vec<u8> {
        let upper: Vec<char> = TABLES.iter().find(|t| t.0 == name).unwrap().1.chars().collect();
        let byte = |c: char| if c.is_ascii() { c as u8 } else { 0x80 + upper.iter().position(|u| *u == c).unwrap() as u8 };
        text.chars().map(byte).collect()
    }

    /// Without a language: every line must come out right, and nothing Western European may become
    /// something else.
    #[test]
    fn ost_och_vast() {
        for words in [
            "Był już późny wieczór, więc wyszłam. Możesz mi pomóc?",
            "Příliš žluťoučký kůň úpěl ďábelské ódy. Kdo tě poslal? Můžeš už jít, řekni něco.",
            "Možete li mi reći što se događa? Čekaj, došla je večeras i želi razgovarati.",
            "Kaj počneš? Že dolgo te čakam, res želim, da prideš domov.",
            "Hová mész? Nincs időm, az ő fülű nyúl. Egy erdőben élt a hűséges őr.",
            "Bună seara. Vreau să ştiu ce faceţi şi unde aţi fost. Aşteaptă puţin, îşi aminteşte.",
            "Mám veľmi rád túto krajinu. Ešte neviem, či prídeš, ľúbim ťa a všetko bude dobré.",
        ] {
            assert_eq!(to_text_as(&packed(words, "windows-1250"), None, None), words);
        }
        for words in [
            "Où est-il ? À l'hôtel, très près de la mère. Ça va, Noël ? Le père de Miloš, Miloš lui-même et sa sœur, là-bas.",
            "¿Qué pasa? ¡Mañana! El niño está aquí.¿Cómo? 25 m³ de agua, la 1ª y el 2º.",
            "Perché è così? Più tardi andrò in città, sì. È già qui.",
            "Jeg så en rød bæk på øen. Hvad gør du, Søren? Få æbler, òg ègde.",
            "Não, as ações são ótimas. Põe à mesa, você e o avô. As lições dos corações.",
            "Var är du? Jag sålde båten för £50 på ön. Café à la carte, 10 m² och 5 m³.",
            "Größe, Äpfel, über und süß. Übermorgen fährt Zoë.",
            "Põhjas öösel jäi külm, šokolaad ja žürii. Õhtul läks täiesti pimedaks, šašlõkk.",
            "Þetta er allt í lagi, ég æfði það. Hvað ertu að gera, Ævar?",
        ] {
            assert_eq!(to_text_as(&packed(words, "windows-1252"), None, None), words);
        }
    }

    #[test]
    fn sprak_och_gissning() {
        let time = "1\n00:00:01,000 --> 00:00:02,000\n";
        for (name, words) in [
            ("windows-1251", "Привет, как у тебя дела сегодня?"),
            ("koi8-r", "Привет, как у тебя дела сегодня?"),
            ("windows-1253", "Καλημέρα, τι κάνεις σήμερα;"),
            ("windows-1255", "שלום, מה שלומך היום?"),
            ("windows-1256", "مرحبا كيف حالك اليوم"),
            ("windows-874", "สวัสดีครับ วันนี้เป็นอย่างไร"),
        ] {
            let text = format!("{time}<i>{words}</i>\n");
            assert_eq!(to_text_as(&packed(&text, name), None, None), text, "{name}");
        }
        let polish = format!("{time}Zażółć gęślą jaźń\n");
        let data = packed(&polish, "windows-1250");
        assert_eq!(to_text_as(&data, None, Some("pol")), polish);
        assert_eq!(to_text_as(&data, Some("CP1250"), None), polish);
        assert_eq!(to_text_as(&data, None, None), polish);
        assert_ne!(to_text_as(&data, None, Some("fre")), polish, "språket går före gissningen");
        assert_eq!(to_text_as(polish.as_bytes(), Some("windows-1251"), Some("ru")), polish, "UTF-8 går före");
        assert_eq!(to_text_as(b"sm\xf6rg\xe5s", None, Some("sv")), "smörgås");
        let bare: Vec<u8> = polish.encode_utf16().flat_map(u16::to_le_bytes).collect();
        assert_eq!(to_text_as(&bare, None, None), polish);
        assert_eq!(to_text_as(&[], None, None), "");
    }
}
