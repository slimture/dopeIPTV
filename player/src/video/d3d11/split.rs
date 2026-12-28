//! Delar upp en avkodad bild i två texturer som OpenGL kan få, på kortet.
//!
//! I Direct3D 11 går ett plan ur NV12 eller P010 inte att kopiera till en R8-textur, för
//! en kopia kräver samma sorts format. Ett plan går däremot att läsa i ett ritprogram,
//! genom en vy i planets format, men inte ur en rad av ytor som avkodaren skriver till.
//! Därför kopieras den synliga delen först till en egen NV12-textur, och ritas sedan plan
//! för plan (DXGI_FORMAT_NV12, D3D11_BIND_DECODER och CopySubresourceRegion hos Microsoft).
use std::any::Any;
use std::ffi::{CStr, c_char, c_void};
use std::ptr::{null, null_mut};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use super::direct::{Sheets, Way};
use super::system::{Com, Device, Guid, Hresult, MappedResource, S_OK, TextureDesc, made};
use crate::video::card::Fault;
use crate::video::card::surfaces::{Res, Visible, lock};

const DXGI_RESOURCE: Guid = Guid(0x035f3ab4, 0x482e, 0x4e50, [0xb4, 0x1f, 0x8a, 0x7f, 0x8b, 0xd8, 0x96, 0x0b]);
const KEYED_MUTEX: Guid = Guid(0x9d8e1289, 0xd7b3, 0x465f, [0x81, 0x26, 0x25, 0x0e, 0x34, 0x9a, 0xf8, 0x5d]);

const SHADER_RESOURCE: u32 = 0x8;
const RENDER_TARGET: u32 = 0x20;
const SHARED_KEYEDMUTEX: u32 = 0x100;
/// Så många millisekunder väntar vi på låset i en textur. OpenGL har det bara under en kopia.
const LOCK: u32 = 500;
/// Så länge får en hämtning till datorns minne ta.
const PATIENCE: Duration = Duration::from_secs(2);

/// En trekant över hela ytan, och punkten rakt under.
const PROGRAM: &str = "
Texture2D<float4> plane : register(t0);
float4 corner(uint n : SV_VertexID) : SV_Position {
    return float4(n == 2 ? 3.0 : -1.0, n == 1 ? 3.0 : -1.0, 0.0, 1.0);
}
float4 same(float4 at : SV_Position) : SV_Target {
    return plane.Load(int3(int2(at.xy), 0));
}";

#[repr(C)]
struct SourceDesc {
    format: u32,
    dimension: u32,
    first_mip: u32,
    mips: u32,
    unused: [u32; 2],
}

#[repr(C)]
struct Region {
    from: [u32; 3],
    to: [u32; 3],
}

/// Formaten för de två texturerna: R8 och RG8, eller R16 och RG16.
pub fn formats(deep: bool) -> [u32; 2] {
    if deep { [56, 35] } else { [61, 49] }
}

/// Ritprogrammen och bilden emellan, för en ström och en storlek.
pub struct Splitter {
    middle: Com,
    planes: [Com; 2],
    corner: Com,
    same: Com,
}

type Compile = unsafe extern "system" fn(
    *const c_void, usize, *const c_char, *const c_void, *mut c_void, *const c_char, *const c_char, u32, u32, *mut *mut c_void, *mut *mut c_void,
) -> Hresult;
type Unbound = unsafe extern "system" fn(*mut c_void, u32, u32, *const *mut c_void);

fn compile(entry: &CStr, target: &CStr) -> Res<Com> {
    let found = crate::library::system32("d3dcompiler_47.dll", c"D3DCompile").ok_or("Windows saknar d3dcompiler_47.dll")?;
    // SAFETY: funktionen har den typen.
    let compile = unsafe { std::mem::transmute::<*mut c_void, Compile>(found) };
    let (mut code, mut said) = (null_mut(), null_mut());
    // SAFETY: texten lever, och resten får vara tomt.
    let result = unsafe { compile(PROGRAM.as_ptr().cast(), PROGRAM.len(), null(), null(), null_mut(), entry.as_ptr(), target.as_ptr(), 0, 0, &mut code, &mut said) };
    // Varningar släpps.
    drop(made(S_OK, said));
    made(result, code).map_err(|code| Fault::Never(format!("ritprogrammet godkändes inte ({code:#010x})")))
}

impl Splitter {
    pub fn new(device: &Device, format: u32, deep: bool, size: (u32, u32)) -> Res<Self> {
        let failed = |code: Hresult| Fault::Never(format!("bilden går inte att dela upp ({code:#010x})"));
        let middle = device.texture(&TextureDesc { width: size.0, height: size.1, mips: 1, array: 1, format, samples: [1, 0], usage: 0, bind: SHADER_RESOURCE, cpu: 0, misc: 0 }).map_err(failed)?;
        type View = unsafe extern "system" fn(*mut c_void, *mut c_void, *const SourceDesc, *mut *mut c_void) -> Hresult;
        let view = |format: u32| {
            let desc = SourceDesc { format, dimension: 4, first_mip: 0, mips: 1, unused: [0; 2] };
            let mut out = null_mut();
            // SAFETY: CreateShaderResourceView. Formatet avgör vilket plan det blir.
            let code = unsafe { device.device.method::<View>(7)(device.device.0, middle.0, &desc, &mut out) };
            made(code, out).map_err(failed)
        };
        let [light, tint] = formats(deep);
        let planes = [view(light)?, view(tint)?];
        type Shader = unsafe extern "system" fn(*mut c_void, *const c_void, usize, *mut c_void, *mut *mut c_void) -> Hresult;
        let shader = |slot: usize, entry: &CStr, target: &CStr| {
            let code = compile(entry, target)?;
            let mut out = null_mut();
            // SAFETY: CreateVertexShader eller CreatePixelShader, med ID3DBlob: pekaren är 3 och längden 4.
            let result = unsafe {
                let data = code.method::<unsafe extern "system" fn(*mut c_void) -> *const c_void>(3)(code.0);
                let size = code.method::<unsafe extern "system" fn(*mut c_void) -> usize>(4)(code.0);
                device.device.method::<Shader>(slot)(device.device.0, data, size, null_mut(), &mut out)
            };
            made(result, out).map_err(failed)
        };
        let (corner, same) = (shader(12, c"corner", c"vs_4_0")?, shader(15, c"same", c"ps_4_0")?);
        Ok(Self { middle, planes, corner, same })
    }

    /// Kopierar den synliga delen av en yta till texturerna. Ingen annan får använda
    /// kontexten under tiden (`Device::turn`).
    pub fn run(&self, device: &Device, from: &Com, slice: u32, visible: Visible, to: &Split) -> Res<()> {
        type Copy = unsafe extern "system" fn(*mut c_void, *mut c_void, u32, u32, u32, u32, *mut c_void, u32, *const Region);
        type SetShader = unsafe extern "system" fn(*mut c_void, *mut c_void, *const c_void, u32);
        type Targets = unsafe extern "system" fn(*mut c_void, u32, *const *mut c_void, *mut c_void);
        let (x, y, width, height) = visible;
        let region = Region { from: [x, y, 0], to: [x + width, y + height, 1] };
        let context = &device.context;
        let held = to.lock()?;
        // SAFETY: allt lever, och måtten är jämna och ryms i ytan (`Pool::take`).
        unsafe {
            context.method::<Copy>(46)(context.0, self.middle.0, 0, 0, 0, 0, from.0, slice, &region);
            // Inget hörn i minnet, trekanter, och våra ritprogram.
            context.method::<unsafe extern "system" fn(*mut c_void, *mut c_void)>(17)(context.0, null_mut());
            context.method::<unsafe extern "system" fn(*mut c_void, u32)>(24)(context.0, 4);
            context.method::<SetShader>(11)(context.0, self.corner.0, null(), 0);
            context.method::<SetShader>(9)(context.0, self.same.0, null(), 0);
            for (n, (plane, target)) in self.planes.iter().zip(&to.targets).enumerate() {
                let area = [0.0, 0.0, (width >> n) as f32, (height >> n) as f32, 0.0, 1.0f32];
                context.method::<Targets>(33)(context.0, 1, &target.0, null_mut());
                context.method::<unsafe extern "system" fn(*mut c_void, u32, *const [f32; 6])>(44)(context.0, 1, &area);
                context.method::<Unbound>(8)(context.0, 0, 1, &plane.0);
                context.method::<unsafe extern "system" fn(*mut c_void, u32, u32)>(13)(context.0, 3, 0);
            }
            context.method::<Unbound>(8)(context.0, 0, 1, &null_mut());
            context.method::<Targets>(33)(context.0, 0, null(), null_mut());
            // End, som slår om när allt ovan är klart.
            context.method::<unsafe extern "system" fn(*mut c_void, *mut c_void)>(28)(context.0, to.done.0);
        }
        drop(held);
        // SAFETY: Flush, så att det börjar.
        unsafe { context.method::<unsafe extern "system" fn(*mut c_void)>(111)(context.0) };
        if device.lost() { Err(Fault::Gone("kortet är borta".into())) } else { Ok(()) }
    }
}

/// Låsen i texturerna, för `Way::Mutex`, så länge den här finns.
struct Held<'a>(&'a [Com]);

impl Drop for Held<'_> {
    fn drop(&mut self) {
        for mutex in self.0 {
            // SAFETY: ReleaseSync på ett lås som vi har.
            unsafe { mutex.method::<unsafe extern "system" fn(*mut c_void, u64) -> Hresult>(9)(mutex.0, 0) };
        }
    }
}

/// Två texturer som OpenGL kan få.
pub struct Split {
    device: Arc<Device>,
    textures: [Com; 2],
    targets: [Com; 2],
    /// Tom när drivrutinen sköter turordningen.
    mutexes: Vec<Com>,
    handles: [usize; 2],
    done: Com,
    deep: bool,
    size: (u32, u32),
    /// Där de hamnar när någon vill ha punkterna.
    stages: [Mutex<Option<Com>>; 2],
}

impl Split {
    pub fn new(device: &Arc<Device>, way: Way, deep: bool, size: (u32, u32)) -> Res<Self> {
        let failed = |code: Hresult| Fault::Gone(format!("texturen går inte att skapa ({code:#010x})"));
        let misc = if way == Way::Mutex { SHARED_KEYEDMUTEX } else { 0 };
        let texture = |n: usize| {
            let desc = TextureDesc { width: size.0 >> n, height: size.1 >> n, mips: 1, array: 1, format: formats(deep)[n], samples: [1, 0], usage: 0, bind: SHADER_RESOURCE | RENDER_TARGET, cpu: 0, misc };
            device.texture(&desc).map_err(failed)
        };
        let textures = [texture(0)?, texture(1)?];
        type Target = unsafe extern "system" fn(*mut c_void, *mut c_void, *const c_void, *mut *mut c_void) -> Hresult;
        let target = |texture: &Com| {
            let mut out = null_mut();
            // SAFETY: CreateRenderTargetView på hela texturen.
            let code = unsafe { device.device.method::<Target>(9)(device.device.0, texture.0, null(), &mut out) };
            made(code, out).map_err(failed)
        };
        let targets = [target(&textures[0])?, target(&textures[1])?];
        let (mut mutexes, mut handles) = (Vec::new(), [0; 2]);
        if way == Way::Mutex {
            for (texture, handle) in textures.iter().zip(&mut handles) {
                mutexes.push(texture.query(&KEYED_MUTEX).ok_or("texturen har inget lås")?);
                let resource = texture.query(&DXGI_RESOURCE).ok_or("texturen går inte att lämna ut")?;
                let mut out = null_mut();
                // SAFETY: GetSharedHandle.
                let code = unsafe { resource.method::<unsafe extern "system" fn(*mut c_void, *mut *mut c_void) -> Hresult>(8)(resource.0, &mut out) };
                if code < 0 || out.is_null() {
                    return Err(failed(code));
                }
                *handle = out as usize;
            }
        }
        let mut done = null_mut();
        // SAFETY: CreateQuery, med D3D11_QUERY_EVENT.
        let code = unsafe { device.device.method::<unsafe extern "system" fn(*mut c_void, *const [u32; 2], *mut *mut c_void) -> Hresult>(24)(device.device.0, &[0, 0], &mut done) };
        let done = made(code, done).map_err(failed)?;
        Ok(Self { device: device.clone(), textures, targets, mutexes, handles, done, deep, size, stages: Default::default() })
    }

    /// Texturerna är Direct3D:s tills svaret släpps.
    fn lock(&self) -> Res<Held<'_>> {
        for (n, mutex) in self.mutexes.iter().enumerate() {
            // SAFETY: AcquireSync. Bara S_OK betyder att vi fick det.
            let code = unsafe { mutex.method::<unsafe extern "system" fn(*mut c_void, u64, u32) -> Hresult>(8)(mutex.0, 0, LOCK) };
            if code != S_OK {
                drop(Held(&self.mutexes[..n]));
                return Err(Fault::Gone(format!("OpenGL släppte inte texturen ({code:#010x})")));
            }
        }
        Ok(Held(&self.mutexes))
    }
}

impl Sheets for Split {
    fn device(&self) -> *mut c_void {
        self.device.device.0
    }

    fn keep(&self) -> Arc<dyn Any + Send + Sync> {
        self.device.clone()
    }

    fn texture(&self, sheet: usize) -> *mut c_void {
        self.textures[sheet].0
    }

    fn handle(&self, sheet: usize) -> *mut c_void {
        self.handles[sheet] as *mut c_void
    }

    fn ready(&self) -> Res<bool> {
        let context = &self.device.context;
        let mut yes = 0i32;
        // SAFETY: GetData på en fråga av sorten som svarar med en BOOL, utan att skicka något nytt.
        let code = unsafe { context.method::<unsafe extern "system" fn(*mut c_void, *mut c_void, *mut i32, u32, u32) -> Hresult>(29)(context.0, self.done.0, &mut yes, 4, 1) };
        if code < 0 { Err(self.device.fault("kortet svarar inte om bilden", code)) } else { Ok(code == S_OK && yes != 0) }
    }

    fn read(&self, sheet: usize, take: &mut dyn FnMut(&[u8], usize)) -> Res<()> {
        let (width, height) = (self.size.0 >> sheet, self.size.1 >> sheet);
        let mut place = lock(&self.stages[sheet]);
        if place.is_none() {
            *place = Some(self.device.staging((width, height), formats(self.deep)[sheet]).map_err(|code| self.device.fault("minnet för bilden går inte att skapa", code))?);
        }
        let stage = place.as_ref().ok_or("inget minne")?;
        {
            let _turn = lock(&self.device.turn);
            let _held = self.lock()?;
            self.device.copy(stage, &self.textures[sheet], 0);
        }
        let row = width as usize * (sheet + 1) * if self.deep { 2 } else { 1 };
        let start = Instant::now();
        loop {
            let done = self.device.mapped(stage, &mut |mapped: &MappedResource| {
                let pitch = mapped.row_pitch as usize;
                if pitch >= row {
                    // SAFETY: ytan är låst så länge det här pågår, och har så många rader.
                    take(unsafe { std::slice::from_raw_parts(mapped.data.cast_const(), (height as usize - 1) * pitch + row) }, pitch);
                }
            })?;
            if done {
                return Ok(());
            }
            if start.elapsed() > PATIENCE {
                return Err(Fault::Gone("kortet svarar inte".into()));
            }
            std::thread::sleep(Duration::from_millis(1));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::d3d11::system::{NV12, P010};

    /// Ett känt innehåll på en av avkodarens ytor, till de två texturerna och tillbaka.
    #[test]
    fn bilden_delas_upp_ratt() {
        let device = match Device::open() {
            Ok(device) => Arc::new(device),
            Err(why) => return println!("provas inte: {}", why.why()),
        };
        let (width, height) = (64usize, 48usize);
        let visible = (6, 4, 50, 34);
        for (deep, format) in [(false, NV12), (true, P010)] {
            let bits = if deep { 10 } else { 8 };
            let size = if deep { 2 } else { 1 };
            let desc = TextureDesc { width: 64, height: 48, mips: 1, array: 1, format, samples: [1, 0], usage: 3, bind: 0, cpu: 0x30000, misc: 0 };
            let surfaces = TextureDesc { array: 3, usage: 0, cpu: 0, bind: SHADER_RESOURCE, ..desc };
            let (from, surfaces) = match (device.texture(&desc), device.texture(&surfaces)) {
                (Ok(from), Ok(surfaces)) => (from, surfaces),
                (Err(code), _) | (_, Err(code)) => {
                    println!("{bits} bitar provas inte: {code:#010x}");
                    continue;
                }
            };
            // Alla värden förekommer, och de sex lägsta bitarna är noll i tio bitar.
            let value = |x: usize, y: usize| if deep { ((x * 37 + y * 641) % 1024 << 6) as u16 } else { ((x * 7 + y * 31) % 256) as u16 };
            let mut mapped = MappedResource { data: null_mut(), row_pitch: 0, depth_pitch: 0 };
            // SAFETY: Map för att skriva hela ytan, Unmap, och CopySubresourceRegion till den tredje ytan.
            unsafe {
                let context = &device.context;
                let code = context.method::<unsafe extern "system" fn(*mut c_void, *mut c_void, u32, u32, u32, *mut MappedResource) -> Hresult>(14)(context.0, from.0, 0, 2, 0, &mut mapped);
                assert_eq!(code, S_OK);
                for y in 0..height * 3 / 2 {
                    for x in 0..width {
                        let at = mapped.data.add(y * mapped.row_pitch as usize + x * size);
                        at.copy_from_nonoverlapping(value(x, y).to_le_bytes().as_ptr(), size);
                    }
                }
                context.method::<unsafe extern "system" fn(*mut c_void, *mut c_void, u32)>(15)(context.0, from.0, 0);
                type Copy = unsafe extern "system" fn(*mut c_void, *mut c_void, u32, u32, u32, u32, *mut c_void, u32, *const c_void);
                context.method::<Copy>(46)(context.0, surfaces.0, 2, 0, 0, 0, from.0, 0, null());
            }
            let splitter = match Splitter::new(&device, format, deep, (visible.2, visible.3)) {
                Ok(splitter) => splitter,
                Err(why) => {
                    println!("{bits} bitar provas inte: {}", why.why());
                    continue;
                }
            };
            for way in [Way::Interop, Way::Mutex] {
                let split = match Split::new(&device, way, deep, (visible.2, visible.3)) {
                    Ok(split) => split,
                    Err(why) => {
                        println!("{bits} bitar, {way:?} provas inte: {}", why.why());
                        continue;
                    }
                };
                for _ in 0..2 {
                    let _turn = lock(&device.turn);
                    splitter.run(&device, &surfaces, 2, visible, &split).unwrap();
                }
                let start = Instant::now();
                while !split.ready().unwrap() {
                    assert!(start.elapsed() < Duration::from_secs(20));
                    std::thread::sleep(Duration::from_millis(1));
                }
                let mut checked = 0;
                for (n, first) in [(0, 4), (1, height + 2)] {
                    split.read(n, &mut |data, pitch| {
                        for y in 0..34 >> n {
                            for x in 0..50 {
                                let at = y * pitch + x * size;
                                let got = if deep { u16::from_le_bytes([data[at], data[at + 1]]) } else { data[at].into() };
                                assert_eq!(got, value(6 + x, first + y), "{bits} bitar, {way:?}, plan {n}, {x} {y}");
                                checked += 1;
                            }
                        }
                    }).unwrap();
                }
                assert_eq!(checked, 50 * 51);
                println!("{bits} bitar, {way:?}: rätt, handtag {:?}", split.handles.map(|h| h != 0));
            }
        }
    }
}
