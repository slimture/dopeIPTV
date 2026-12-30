//! Against a pretend Wayland server, which follows the rules of the protocol as strictly as a real one:
//! what breaks the connection there ends up in `wrong`. The library libwayland-client is the real one.
use super::*;
use std::collections::HashMap;
use std::io::{Read, Write};
use std::os::fd::IntoRawFd;
use std::os::unix::net::UnixStream;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

mod app {
    use super::super::Proxy;
    use std::ffi::c_int;
    crate::library::library! { "Wayland" in &[c"libwayland-client.so.0"];
        fn wl_display_connect_to_fd(fd: c_int) -> Proxy;
        fn wl_display_disconnect(display: Proxy);
        fn wl_display_dispatch(display: Proxy) -> c_int;
    }
    pub fn ready() -> bool {
        load().is_ok()
    }
    pub unsafe fn connect(fd: c_int) -> Proxy {
        // SAFETY: according to the above.
        unsafe { wl_display_connect_to_fd(fd) }
    }
    pub unsafe fn disconnect(display: Proxy) {
        // SAFETY: according to the above.
        unsafe { wl_display_disconnect(display) }
    }
    pub unsafe fn dispatch(display: Proxy) -> c_int {
        // SAFETY: according to the above.
        unsafe { wl_display_dispatch(display) }
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Thing {
    Registry,
    Compositor,
    Surface,
    Manager,
    Color,
    Feedback,
    Creator,
    Description,
}

/// What the server supports, and how it behaves.
#[derive(Clone, Copy)]
struct Setup {
    colors: bool,
    pq: bool,
    mastering: bool,
    /// Says no to descriptions with values for screen and light.
    simple: bool,
    /// Says no to all descriptions of our own.
    refuses: bool,
    /// Never answers about descriptions.
    silent: bool,
    /// The screen's white and brightest.
    screen: (u32, u32),
}

const HDR: Setup = Setup { colors: true, pq: true, mastering: true, simple: false, refuses: false, silent: false, screen: (203, 1000) };

struct World {
    setup: Setup,
    things: HashMap<u32, Thing>,
    /// What a description says, and whether it is ready. The screen's own is empty.
    creators: HashMap<u32, Vec<(u32, Vec<u32>)>>,
    descriptions: HashMap<u32, (Vec<(u32, Vec<u32>)>, bool)>,
    pending: Option<Vec<(u32, Vec<u32>)>>,
    /// What each `commit` showed: the brightest pixel, zero without a value, or nothing for ordinary picture.
    commits: Vec<Option<u32>>,
    last: Option<Vec<(u32, Vec<u32>)>>,
    made: usize,
    wrong: Vec<String>,
}

struct Server {
    world: Arc<Mutex<World>>,
    out: UnixStream,
}

fn event(out: &mut UnixStream, id: u32, number: u32, values: &[u32]) {
    let size = 8 + values.len() as u32 * 4;
    let all: Vec<u8> = [id, size << 16 | number].iter().chain(values).flat_map(|v| v.to_ne_bytes()).collect();
    let _ = out.write_all(&all);
}

fn text(value: &str) -> Vec<u32> {
    let mut bytes = value.as_bytes().to_vec();
    bytes.push(0);
    let len = bytes.len() as u32;
    bytes.resize(bytes.len().next_multiple_of(4), 0);
    std::iter::once(len).chain(bytes.chunks_exact(4).map(|b| u32::from_ne_bytes(b.try_into().unwrap()))).collect()
}

impl World {
    fn request(&mut self, out: &mut UnixStream, id: u32, number: u32, v: &[u32]) {
        let gone = |out: &mut UnixStream, things: &mut HashMap<u32, Thing>| {
            things.remove(&id);
            event(out, 1, 1, &[id]);
        };
        if id == 1 {
            if number == 0 {
                event(out, v[0], 0, &[1]);
                event(out, 1, 1, &[v[0]]);
            } else {
                self.things.insert(v[0], Thing::Registry);
                let mut all = vec!["wl_compositor", "wl_shm"];
                all.extend(self.setup.colors.then_some("wp_color_manager_v1"));
                for (at, name) in all.into_iter().enumerate() {
                    event(out, v[0], 0, &[&[at as u32 + 1][..], &text(name), &[2]].concat());
                }
            }
            return;
        }
        let Some(&thing) = self.things.get(&id) else { return self.wrong.push(format!("{id} finns inte")) };
        match (thing, number) {
            (Thing::Registry, 0) => {
                let new = *v.last().unwrap();
                self.things.insert(new, if v[0] == 1 { Thing::Compositor } else { Thing::Manager });
                if v[0] == 3 {
                    event(out, new, 0, &[0]);
                    for feature in [Some(0), Some(1), self.setup.mastering.then_some(5)].into_iter().flatten() {
                        event(out, new, 1, &[feature]);
                    }
                    for curve in [Some(2), self.setup.pq.then_some(11)].into_iter().flatten() {
                        event(out, new, 2, &[curve]);
                    }
                    [1, 6].iter().for_each(|&primaries| event(out, new, 3, &[primaries]));
                    event(out, new, 4, &[]);
                }
            }
            (Thing::Compositor, 0) => drop(self.things.insert(v[0], Thing::Surface)),
            (Thing::Surface, 6) => {
                self.last = self.pending.clone();
                let most = |said: &Vec<(u32, Vec<u32>)>| said.iter().find(|s| s.0 == 8).map_or(0, |s| s.1[0]);
                self.commits.push(self.pending.as_ref().map(most));
            }
            (Thing::Manager, 2) => {
                if self.things.values().any(|&t| t == Thing::Color) {
                    self.wrong.push("ytan har redan färger".into());
                }
                self.made += 1;
                self.things.insert(v[0], Thing::Color);
            }
            (Thing::Manager, 3) => drop(self.things.insert(v[0], Thing::Feedback)),
            (Thing::Manager, 5) => {
                self.things.insert(v[0], Thing::Creator);
                self.creators.insert(v[0], Vec::new());
            }
            (Thing::Color, 1) => match self.descriptions.get(&v[0]) {
                Some((said, true)) => self.pending = Some(said.clone()),
                _ => self.wrong.push("beskrivningen är inte klar".into()),
            },
            (Thing::Feedback, 2) => {
                self.things.insert(v[0], Thing::Description);
                self.descriptions.insert(v[0], (Vec::new(), true));
                if !self.setup.silent {
                    event(out, v[0], 1, &[7]);
                }
            }
            (Thing::Creator, 0) => {
                let said = self.creators.remove(&id).unwrap();
                self.check(&said);
                let fine = !self.setup.refuses && !(self.setup.simple && said.len() > 2);
                self.things.insert(v[0], Thing::Description);
                self.descriptions.insert(v[0], (said, fine && !self.setup.silent));
                gone(out, &mut self.things);
                if self.setup.silent {
                } else if fine {
                    event(out, v[0], 1, &[8]);
                } else {
                    event(out, v[0], 0, &[&[1][..], &text("nej")].concat());
                }
            }
            (Thing::Creator, _) => self.creators.get_mut(&id).unwrap().push((number, v.to_vec())),
            (Thing::Description, 1) => {
                let (white, most) = self.setup.screen;
                event(out, v[0], 6, &[50, 10_000, white]);
                event(out, v[0], 8, &[50, most]);
                event(out, v[0], 0, &[]);
                event(out, 1, 1, &[v[0]]);
            }
            (_, 0) => {
                if thing == Thing::Color {
                    self.pending = None;
                }
                gone(out, &mut self.things);
            }
            _ => self.wrong.push(format!("{thing:?} fick {number}")),
        }
    }

    /// The rules for `wp_image_description_creator_params_v1`.
    fn check(&mut self, said: &[(u32, Vec<u32>)]) {
        let get = |number| said.iter().find(|s| s.0 == number).map(|s| &s.1);
        let mut wrong = |what: &str| self.wrong.push(what.into());
        let numbers: Vec<u32> = said.iter().map(|s| s.0).collect();
        if numbers.iter().enumerate().any(|(at, n)| numbers[..at].contains(n)) {
            wrong("en uppgift två gånger");
        }
        if get(1) != Some(&vec![11]) || get(3) != Some(&vec![6]) {
            wrong("inte PQ i BT.2020");
        }
        if !self.setup.mastering && (get(6).is_some() || get(7).is_some()) {
            wrong("servern kan inte uppgifter om skärmen");
        }
        let (darkest, brightest) = get(7).map_or((50, 10_000), |v| (v[0], v[1]));
        let fits = |v: u32| v * 10_000 > darkest && v <= brightest;
        if brightest * 10_000 <= darkest || !get(8).is_none_or(|v| fits(v[0])) || !get(9).is_none_or(|v| fits(v[0]) && v[0] <= get(8).unwrap()[0]) {
            wrong("omöjligt ljus");
        }
    }
}

impl Server {
    /// The server, and the program's end of the connection.
    fn new(setup: Setup) -> (Self, UnixStream) {
        let (ours, theirs) = UnixStream::pair().unwrap();
        let world = World {
            setup, things: HashMap::new(), creators: HashMap::new(), descriptions: HashMap::new(), pending: None, commits: Vec::new(), last: None, made: 0, wrong: Vec::new(),
        };
        let world = Arc::new(Mutex::new(world));
        let (mut from, mut out, told) = (ours.try_clone().unwrap(), ours.try_clone().unwrap(), world.clone());
        std::thread::spawn(move || {
            let mut head = [0; 8];
            while from.read_exact(&mut head).is_ok() {
                let [id, rest] = [0, 4].map(|at| u32::from_ne_bytes(head[at..at + 4].try_into().unwrap()));
                let mut body = vec![0; (rest >> 16) as usize - 8];
                from.read_exact(&mut body).unwrap();
                let values: Vec<u32> = body.chunks_exact(4).map(|b| u32::from_ne_bytes(b.try_into().unwrap())).collect();
                told.lock().unwrap().request(&mut out, id, rest & 0xffff, &values);
            }
        });
        (Self { world, out: ours }, theirs)
    }

    fn world(&self) -> MutexGuard<'_, World> {
        self.world.lock().unwrap()
    }

    /// The window is moved to another screen.
    fn screen(&mut self, screen: (u32, u32)) {
        let mut world = self.world.lock().unwrap();
        world.setup.screen = screen;
        let feedback = world.things.iter().find(|t| *t.1 == Thing::Feedback).map(|t| *t.0);
        event(&mut self.out, feedback.unwrap(), 0, &[9]);
    }
}

/// The program, with a surface and a thread of its own that reads the connection, which Qt has.
struct Client {
    display: Proxy,
    surface: Proxy,
    reader: Option<std::thread::JoinHandle<()>>,
    server: Server,
}

struct Moved(Proxy);
// SAFETY: the connection can be used from several threads.
unsafe impl Send for Moved {}

impl Client {
    fn new(setup: Setup) -> Option<Self> {
        if !app::ready() || load().is_err() {
            println!("libwayland-client finns inte här, så inget provades");
            return None;
        }
        let (server, theirs) = Server::new(setup);
        // SAFETY: the requests follow wayland.xml, and the server has `wl_compositor` as number 1.
        unsafe {
            let display = app::connect(theirs.into_raw_fd());
            assert!(!display.is_null());
            let library = crate::library::open(&[c"libwayland-client.so.0"]).unwrap();
            let find = |name| crate::library::find(library, name).unwrap().cast_const().cast::<Interface>();
            let new = || Value { object: null_mut() };
            let registry = wl_proxy_marshal_array_flags(display, 1, find(c"wl_registry_interface"), 1, 0, [new()].as_mut_ptr());
            let kind = find(c"wl_compositor_interface");
            let mut values = [Value { uint: 1 }, Value { text: (*kind).name }, Value { uint: 1 }, new()];
            let compositor = wl_proxy_marshal_array_flags(registry, 0, kind, 1, 0, values.as_mut_ptr());
            let surface = wl_proxy_marshal_array_flags(compositor, 0, find(c"wl_surface_interface"), 1, 0, [new()].as_mut_ptr());
            let moved = Moved(display);
            let reader = std::thread::spawn(move || {
                let moved = moved;
                while app::dispatch(moved.0) >= 0 {}
            });
            Some(Self { display, surface, reader: Some(reader), server })
        }
    }

    fn colors(&self) -> Colors {
        // SAFETY: the connection lives longer.
        let mut colors = unsafe { Colors::new(self.display) }.unwrap();
        colors.window(self.surface as usize);
        colors
    }

    fn sent(&self, done: impl Fn(&World) -> bool) {
        let end = Instant::now() + Duration::from_secs(5);
        while !done(&self.server.world()) {
            assert!(Instant::now() < end, "{:?}", self.server.world().wrong);
            std::thread::sleep(Duration::from_millis(1));
        }
    }

    /// A picture, the way `Egl::swap` does it. Returns what the server showed.
    fn swap(&self, colors: &mut Colors, light: Option<&Light>) -> Option<u32> {
        let before = self.server.world().commits.len();
        colors.show(null_mut(), light);
        // SAFETY: `wl_surface.commit`.
        unsafe {
            wl_proxy_marshal_array_flags(self.surface, 6, null(), 1, 0, null_mut());
            wl_display_flush(self.display);
        }
        self.sent(|w| w.commits.len() > before);
        self.server.world().commits[before]
    }

    fn fine(&self) {
        assert_eq!(self.server.world().wrong, Vec::<String>::new());
    }
}

impl Drop for Client {
    fn drop(&mut self) {
        let _ = self.server.out.shutdown(std::net::Shutdown::Both);
        self.reader.take().unwrap().join().unwrap();
        // SAFETY: nothing uses it any longer.
        unsafe { app::disconnect(self.display) };
    }
}

fn light(most: u32) -> Light {
    Light { most, average: 0, screen: None }
}

/// Asks the way the film does, until the answer comes. None of the calls may wait.
fn settle(colors: &mut Colors, light: &Light) -> Answer {
    let end = Instant::now() + Duration::from_secs(5);
    loop {
        let answer = colors.ask(light);
        if answer != Answer::Wait {
            return answer;
        }
        assert!(Instant::now() < end, "inget svar");
        std::thread::sleep(Duration::from_millis(1));
    }
}

#[test]
fn ytan_byter_till_hdr_och_tillbaka() {
    let Some(client) = Client::new(HDR) else { return };
    let mut colors = client.colors();
    assert_eq!(client.swap(&mut colors, None), None);
    client.sent(|w| w.things.len() == 3);
    assert_eq!(client.server.world().made, 0, "inget sägs förrän någon frågar");
    assert_eq!(colors.ask(&light(1000)), Answer::Wait, "det första svaret kan inte finnas än");
    assert_eq!(settle(&mut colors, &light(1000)), Answer::Yes);
    assert_eq!(client.server.world().made, 0, "ytan är orörd tills bilden är klar");
    assert_eq!(client.swap(&mut colors, Some(&light(1000))), Some(1000));
    assert_eq!(client.swap(&mut colors, Some(&light(1000))), Some(1000));
    // A brighter film, without the surface being recreated.
    assert_eq!(settle(&mut colors, &light(4000)), Answer::Yes);
    assert_eq!(client.swap(&mut colors, Some(&light(4000))), Some(4000));
    assert_eq!(client.server.world().made, 1);
    assert_eq!(client.swap(&mut colors, None), None);
    assert_eq!(settle(&mut colors, &light(4000)), Answer::Yes);
    assert_eq!(client.swap(&mut colors, Some(&light(4000))), Some(4000));
    // The window is released, and the surface is as before for whoever takes over.
    drop(colors);
    client.sent(|w| !w.things.values().any(|t| [Thing::Color, Thing::Manager, Thing::Feedback, Thing::Description].contains(t)));
    let mut colors = client.colors();
    assert_eq!(client.swap(&mut colors, None), None);
    assert_eq!(settle(&mut colors, &light(1000)), Answer::Yes);
    assert_eq!(client.swap(&mut colors, Some(&light(1000))), Some(1000));
    drop(colors);
    client.fine();
}

#[test]
fn skarmen_avgor() {
    let Some(mut client) = Client::new(Setup { screen: (203, 203), ..HDR }) else { return };
    let mut colors = client.colors();
    assert_eq!(settle(&mut colors, &light(1000)), Answer::No, "en vanlig skärm får vår egen omräkning");
    assert_eq!(client.server.world().made, 0);
    let mut turn = |client: &mut Client, screen, wanted| {
        client.server.screen(screen);
        let end = Instant::now() + Duration::from_secs(5);
        while colors.ask(&light(1000)) != wanted {
            assert!(Instant::now() < end, "{screen:?}");
            std::thread::sleep(Duration::from_millis(1));
        }
    };
    turn(&mut client, (203, 600), Answer::Yes);
    turn(&mut client, (80, 80), Answer::No);
    drop(colors);
    client.fine();
}

#[test]
fn en_server_som_inte_kan_far_inga_konstiga_fragor() {
    for setup in [Setup { colors: false, ..HDR }, Setup { pq: false, ..HDR }, Setup { refuses: true, ..HDR }] {
        let Some(client) = Client::new(setup) else { return };
        let mut colors = client.colors();
        assert_eq!(settle(&mut colors, &light(1000)), Answer::No);
        assert_eq!(client.swap(&mut colors, None), None);
        assert_eq!(client.server.world().made, 0);
        drop(colors);
        client.fine();
    }
}

#[test]
fn en_server_som_inte_svarar_stoppar_inget() {
    let Some(client) = Client::new(Setup { silent: true, ..HDR }) else { return };
    let mut colors = client.colors();
    let begun = Instant::now();
    for _ in 0..200 {
        assert_eq!(colors.ask(&light(1000)), Answer::Wait);
        assert!(colors.waiting());
    }
    assert!(begun.elapsed() < Duration::from_secs(1), "{:?}", begun.elapsed());
    assert_eq!(client.swap(&mut colors, None), None);
    drop(colors);
    client.fine();
}

#[test]
fn filmens_uppgifter_skickas_om_servern_kan() {
    let screen = crate::demux::Mastering { primaries: [(34_000, 16_000), (13_250, 34_500), (7500, 3000)], white: (15_635, 16_450), brightest: 10_000_000, darkest: 50 };
    let film = Light { most: 850, average: 200, screen: Some(screen) };
    let places = vec![680_000, 320_000, 265_000, 690_000, 150_000, 60_000, 312_700, 329_000];
    let all = vec![(1, vec![11]), (3, vec![6]), (6, places), (7, vec![50, 1000]), (8, vec![850]), (9, vec![200])];
    for (setup, wanted) in [
        (HDR, all.clone()),
        (Setup { mastering: false, ..HDR }, [&all[..2], &all[4..]].concat()),
        (Setup { simple: true, ..HDR }, all[..2].to_vec()),
    ] {
        let Some(client) = Client::new(setup) else { return };
        let mut colors = client.colors();
        assert_eq!(settle(&mut colors, &film), Answer::Yes);
        client.swap(&mut colors, Some(&film));
        assert_eq!(client.server.world().last, Some(wanted));
        drop(colors);
        client.fine();
    }
    // The dimmest that `Light` lets through does not violate the protocol.
    let Some(client) = Client::new(HDR) else { return };
    let mut colors = client.colors();
    let odd = Light { most: 100, average: 1, screen: Some(crate::demux::Mastering { brightest: 1_000_000, darkest: 10_000, ..screen }) };
    assert_eq!(settle(&mut colors, &odd), Answer::Yes);
    drop(colors);
    client.fine();
}

#[test]
fn en_bruten_forbindelse_ar_bara_ett_nej() {
    let Some(client) = Client::new(HDR) else { return };
    let mut colors = client.colors();
    assert_eq!(settle(&mut colors, &light(1000)), Answer::Yes);
    let _ = client.server.out.shutdown(std::net::Shutdown::Both);
    let end = Instant::now() + Duration::from_secs(5);
    while colors.ask(&light(1000)) != Answer::No {
        assert!(Instant::now() < end);
        std::thread::sleep(Duration::from_millis(1));
    }
}
