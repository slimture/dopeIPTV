//! Ytor som är utlånade till den som ritar, för korten i `surfaces.rs`.
//!
//! Avkodaren får läsa en utlånad yta som referens, men den får ingen ny bild förrän lånet är
//! släppt. Därför har sessionen lika många ytor till som det får vara lån, och avkodaren blir
//! aldrig utan. Tar lånen slut går nästa bild genom datorns minne.
use std::sync::{Arc, Mutex};

use super::pixels::black;
use super::surfaces::{Mapped, Needs, Session, Shared, lock};
use crate::video::{Card, Pixels};

/// Så mycket av kortets minne får de utlånade ytorna ta, som i Vulkanvägen.
const MEMORY: u64 = 640 << 20;
/// Bilder som väntar på sin tur, avkodas eller ritas. Utöver dem håller strömmen kvar sina referenser.
pub const OWN: u32 = 12;
/// Så många till kan ligga färdiga i förväg.
const AHEAD: usize = 12;

/// Så många ytor får vara utlånade på en gång.
pub fn most(needs: &Needs, refs: u32) -> usize {
    let (width, height) = needs.room();
    let bytes = u64::from(width) * u64::from(height) * 3 / 2 * if needs.depth > 8 { 2 } else { 1 };
    ((MEMORY / bytes.max(1)) as usize).clamp(6, refs as usize + OWN as usize + AHEAD)
}

/// Hur det gick att lämna ut en yta.
pub enum Lend {
    /// Kortet är inte klart med bilden än.
    Later,
    /// Bilden, när den har fått sitt lån.
    Ready(Box<dyn FnOnce(Loan) -> Arc<dyn Card>>),
    /// Den får gå genom datorns minne, och resten av strömmen med den.
    Not(&'static str),
}

/// Ytorna som är utlånade just nu.
pub struct Lent {
    pub most: usize,
    refs: usize,
    out: Mutex<Vec<usize>>,
    refused: Mutex<Option<&'static str>>,
}

impl Lent {
    pub fn new(most: usize, refs: u32) -> Self {
        Self { most, refs: refs as usize, out: Mutex::default(), refused: Mutex::new(None) }
    }

    pub fn none(why: &'static str) -> Self {
        Self { refused: Mutex::new(Some(why)), ..Self::new(0, 0) }
    }

    pub fn has(&self, surface: usize) -> bool {
        lock(&self.out).contains(&surface)
    }

    pub fn refuse(&self, why: &'static str) {
        *lock(&self.refused) = Some(why);
    }
}

/// En session, sedd från den som har lånat en yta.
trait Lender: Send + Sync {
    fn back(&self, surface: usize);
    fn pixels(&self, surface: usize) -> Pixels;
    fn spare(&self) -> usize;
}

impl<T: Session> Lender for Shared<T> {
    fn back(&self, surface: usize) {
        lock(&self.lent.out).retain(|&s| s != surface);
    }

    fn pixels(&self, surface: usize) -> Pixels {
        let mut pixels = None;
        let loaded = self.session.load(surface, &mut |m: Mapped| pixels = Some(self.planes(m)));
        loaded.ok().and(pixels).unwrap_or_else(|| black(self.needs.width as usize, self.needs.height as usize, self.needs.depth > 8))
    }

    fn spare(&self) -> usize {
        self.lent.most.saturating_sub(self.lent.refs + OWN as usize)
    }
}

/// En utlånad yta. Avkodaren får den tillbaka när lånet släpps.
pub struct Loan {
    lender: Arc<dyn Lender>,
    surface: usize,
}

impl Drop for Loan {
    fn drop(&mut self) {
        self.lender.back(self.surface);
    }
}

impl Loan {
    pub(super) fn new<T: Session>(shared: &Arc<Shared<T>>, surface: usize) -> Result<Self, &'static str> {
        if let Some(why) = *lock(&shared.lent.refused) {
            return Err(why);
        }
        let mut out = lock(&shared.lent.out);
        if out.len() >= shared.lent.most {
            return Err("minnet på kortet räckte inte till en bild");
        }
        out.push(surface);
        Ok(Self { lender: shared.clone(), surface })
    }

    /// Hela den kodade bilden i datorns minne. Svart när kortet är borta och bilden med det.
    pub fn pixels(&self) -> Pixels {
        self.lender.pixels(self.surface)
    }

    /// Så många färdiga bilder får vänta i förväg utan att lånen tar slut.
    pub fn spare(&self) -> usize {
        self.lender.spare()
    }
}
