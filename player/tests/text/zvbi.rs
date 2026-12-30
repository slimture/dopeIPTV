//! libzvbi as the reference for teletext: a small C program that runs alongside.
use crate::common::Temp;
use std::process::Command;

const PROGRAM: &str = r#"
#include <libzvbi.h>
#include <stdio.h>
#include <string.h>
static vbi_decoder *vbi;
static int wanted, level;
static void page(vbi_event *e, void *user) {
    vbi_page pg;
    if (e->ev.ttx_page.pgno != wanted) return;
    if (!vbi_fetch_vt_page(vbi, &pg, wanted, e->ev.ttx_page.subno, level, 25, 0)) return;
    printf("page\n");
    for (int n = 0; n < 25 * pg.columns; n++) {
        vbi_char *c = pg.text + n;
        if (n % pg.columns >= 40) continue;
        printf("%x %x %x %d %d %d %d %d %d\n", c->unicode, pg.color_map[c->foreground], pg.color_map[c->background],
               c->size, c->opacity, c->flash, c->conceal, c->bold, c->italic);
    }
    vbi_unref_page(&pg);
}
int main(int argc, char **argv) {
    int region;
    double time = 0;
    vbi_sliced line;
    sscanf(argv[1], "%x", &wanted);
    sscanf(argv[2], "%d", &region);
    sscanf(argv[3], "%d", &level);
    FILE *in = fopen(argv[4], "rb");
    vbi = vbi_decoder_new();
    vbi_teletext_set_default_region(vbi, region);
    vbi_event_handler_register(vbi, VBI_EVENT_TTX_PAGE, page, NULL);
    memset(&line, 0, sizeof line);
    line.id = VBI_SLICED_TELETEXT_B;
    line.line = 7;
    while (fread(line.data, 1, 42, in) == 42) { vbi_decode(vbi, &line, 1, time); time += 0.04; }
    fclose(in);
    vbi_decoder_delete(vbi);
    return 0;
}
"#;

pub struct Zvbi {
    program: Temp,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Cell {
    pub c: char,
    pub color: [u8; 3],
    pub background: [u8; 3],
    /// 0 ordinary, 1 wide, 2 tall, 3 both. Above 3: covered by another.
    pub size: u8,
    pub visible: bool,
    pub flash: bool,
    pub concealed: bool,
    pub bold: bool,
    pub italic: bool,
}

impl Zvbi {
    pub fn new(name: &str) -> Self {
        let source = Temp::with(&format!("{name}.c"), PROGRAM.as_bytes());
        let program = Temp::new(&format!("{name}-zvbi"));
        let done = Command::new("cc").args(["-o", &program.0, &source.0, "-lzvbi"]).output();
        let done = done.expect("testerna behöver en C-kompilator");
        assert!(done.status.success(), "testerna behöver libzvbi: {}", String::from_utf8_lossy(&done.stderr));
        Self { program }
    }

    /// The page every time it is finished, with 25 rows and 40 columns.
    pub fn pages(&self, lines: &[[u8; 42]], page: u32, region: u32, level: u32) -> Vec<Vec<Cell>> {
        let input = Temp::with(&format!("{page:x}-{:?}.ttx", std::thread::current().id()), &lines.concat());
        let args = [format!("{page:x}"), region.to_string(), level.to_string(), input.0.clone()];
        // Under wine it is run through tests/ombud.
        let mut command = if cfg!(windows) { Command::new("kor") } else { Command::new(&self.program.0) };
        if cfg!(windows) {
            command.arg(&self.program.0);
        }
        let output = command.args(args).output().unwrap();
        assert!(output.status.success());
        let mut pages: Vec<Vec<Cell>> = Vec::new();
        for line in String::from_utf8(output.stdout).unwrap().lines() {
            if line == "page" {
                pages.push(Vec::new());
                continue;
            }
            let v: Vec<&str> = line.split(' ').collect();
            let hex = |n: usize| u32::from_str_radix(v[n], 16).unwrap();
            // libzvbi puts red lowest.
            let color = |n: usize| [hex(n) as u8, (hex(n) >> 8) as u8, (hex(n) >> 16) as u8];
            pages.last_mut().unwrap().push(Cell {
                c: char::from_u32(hex(0)).unwrap(),
                color: color(1),
                background: color(2),
                size: v[3].parse().unwrap(),
                visible: v[4] != "0",
                flash: v[5] == "1",
                concealed: v[6] == "1",
                bold: v[7] == "1",
                italic: v[8] == "1",
            });
        }
        assert!(pages.iter().all(|p| p.len() == 1000));
        pages
    }
}
