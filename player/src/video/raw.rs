//! A parameter set as it was in the stream.
use std::sync::Arc;

/// Never counts as different: the parsed content decides whether something has changed.
#[derive(Clone)]
pub struct Raw(pub Arc<[u8]>);

impl Default for Raw {
    fn default() -> Self {
        Self(Arc::new([]))
    }
}

impl From<&[u8]> for Raw {
    fn from(nal: &[u8]) -> Self {
        Self(nal.into())
    }
}

impl PartialEq for Raw {
    fn eq(&self, _: &Self) -> bool {
        true
    }
}

impl Eq for Raw {}

impl std::fmt::Debug for Raw {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        write!(f, "{} byte", self.0.len())
    }
}
