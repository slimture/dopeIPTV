//! Så mycket minne får en avkodare ta till bilder. En ström kan begära långt mer än
//! den visar: sexton referenser i 8K med full färg är flera gigabyte ur några kilobyte.
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

/// Telefoner och tv-boxar har 2 till 4 GB till allt, och systemet stoppar den app som tar
/// för mycket. 4K i 10 bitar tog 320 till 550 MB i provet (se docs/ide.md). Ett program
/// i 32 bitar når inte mer än så någon annanstans heller.
const SMALL: bool = cfg!(any(target_os = "android", target_os = "ios", target_os = "tvos", target_pointer_width = "32"));

/// Så många byte får bilderna ta när ingen har sagt något annat.
pub const USUAL: usize = if SMALL { 768 << 20 } else { 3 << 30 };

/// Felet för en bild som inte ryms.
pub const TOO_MUCH: &str = "bilden kräver mer minne än avkodaren får ta";

/// Den största bilden som tas emot, i lumapunkter: 8192x4352, nivå 6 i HEVC.
pub const MAX_AREA: usize = 35_651_584;

/// Tar någon avkodare emot så stora bilder?
pub fn is_size(width: usize, height: usize) -> bool {
    width > 0 && height > 0 && width.saturating_mul(height) <= MAX_AREA
}

/// Så många byte är utlånade just nu, för en avkodare.
#[derive(Clone, Default)]
pub struct Ledger(Arc<AtomicUsize>);

impl Ledger {
    pub fn bytes(&self) -> usize {
        self.0.load(Ordering::Acquire)
    }

    /// Bokför `bytes` tills det som kommer tillbaka släpps.
    pub fn charge(&self, bytes: usize) -> Charge {
        self.0.fetch_add(bytes, Ordering::AcqRel);
        Charge { ledger: self.clone(), bytes }
    }
}

/// En post i bokföringen.
pub struct Charge {
    ledger: Ledger,
    bytes: usize,
}

impl Drop for Charge {
    fn drop(&mut self) {
        self.ledger.0.fetch_sub(self.bytes, Ordering::AcqRel);
    }
}

/// Det en avkodare får ta, och hur det har gått. Från två tredjedelar av det avkodas
/// färre bilder samtidigt, och en bild som ändå inte ryms avkodas inte.
#[derive(Clone)]
pub struct Budget {
    pub most: usize,
    /// Bilderna som någon håller: referenserna, de som avkodas och de som väntar på
    /// att visas eller visas.
    pub lent: Ledger,
    /// Bilder som inte fick plats.
    pub refused: u64,
}

impl Default for Budget {
    fn default() -> Self {
        Self::new(USUAL)
    }
}

impl Budget {
    pub fn new(most: usize) -> Self {
        Self { most, lent: Ledger::default(), refused: 0 }
    }

    /// Ser till att `need` byte till ryms, om det så är genom att vänta in bilder som är på
    /// gång. `fewer` väntar tills en av dem är färdig, och är falskt när det redan är högst
    /// så många som den fick veta. `shrink` släpper det lediga ner till så många byte.
    pub fn make_room(&self, need: usize, mut fewer: impl FnMut(usize) -> bool, shrink: impl FnOnce(usize)) -> Result<(), &'static str> {
        let roomy = self.most / 3 * 2;
        let over = |limit: usize| self.lent.bytes().saturating_add(need) > limit;
        // En bild får vara på gång bredvid den nya så länge det går, så att trådarna har
        // att göra också när en bild inte räcker till alla.
        while over(roomy) && fewer(1) {}
        while over(self.most) && fewer(0) {}
        // Det lediga räknas in i samma utrymme.
        shrink(roomy.saturating_sub(self.lent.bytes()));
        if over(self.most) { Err(TOO_MUCH) } else { Ok(()) }
    }
}

/// Släpper det äldsta lediga tills högst `most` byte är kvar. Ger hur många som är kvar.
pub fn shrink<T>(free: &mut Vec<T>, most: usize, size: impl Fn(&T) -> usize) -> usize {
    let mut bytes: usize = free.iter().map(&size).sum();
    let mut gone = 0;
    while bytes > most && gone < free.len() {
        bytes -= size(&free[gone]);
        gone += 1;
    }
    free.drain(..gone);
    bytes
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn farre_pa_en_gang_innan_nagot_nekas() {
        let budget = Budget::new(900);
        let mut running: Vec<Charge> = (0..4).map(|_| budget.lent.charge(200)).collect();
        let mut asked = Vec::new();
        let mut free = usize::MAX;
        let mut fewer = |least: usize| {
            asked.push(least);
            running.len() > least && { running.pop(); true }
        };
        // 800 och 200 till är över 600: två får bli klara, så 400 och 200 ryms.
        assert_eq!(budget.make_room(200, &mut fewer, |most| free = most), Ok(()));
        assert_eq!((budget.lent.bytes(), free), (400, 200));
        // En får vara på gång så länge taket håller, och ingen när det inte gör det.
        assert_eq!(budget.make_room(600, &mut fewer, drop), Ok(()));
        assert_eq!(budget.lent.bytes(), 200);
        assert_eq!(budget.make_room(900, &mut fewer, drop), Ok(()));
        let _held = budget.lent.charge(1);
        assert_eq!(budget.make_room(900, &mut fewer, drop), Err(TOO_MUCH));
        assert_eq!(budget.make_room(usize::MAX, &mut fewer, drop), Err(TOO_MUCH));
        assert_eq!(asked, [1, 1, 1, 1, 1, 0, 1, 0, 1, 0]);
    }

    #[test]
    fn det_aldsta_lediga_slapps_forst() {
        let mut free = vec![5, 4, 3];
        assert_eq!((shrink(&mut free, 7, |n| *n), &free[..]), (7, &[4, 3][..]));
        assert_eq!((shrink(&mut free, 0, |n| *n), free.len()), (0, 0));
    }
}
