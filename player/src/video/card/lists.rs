//! The references in H.264 the way a GPU gets them. The GPU builds the lists itself.
use super::Fault;
use crate::video::h264::slice::SliceType;
use crate::video::h264::{Mark, Picture, RefFrame, RefPic, Slice, lists_from};

fn never(why: &str) -> Fault {
    Fault::Never(why.into())
}

/// Those of the stream's references that the GPU is to be told about. `there` says which
/// pictures are on the GPU.
pub fn listed(picture: &Picture, there: impl Fn(u32) -> bool) -> Result<Vec<RefFrame>, Fault> {
    let first = |s: &Slice| s.header.first_mb_in_slice;
    if picture.pps.slice_groups.is_some() || picture.slices.windows(2).any(|w| first(&w[0]) >= first(&w[1])) {
        return Err(never("slices in another order"));
    }
    if picture.slices.iter().any(|s| matches!(s.header.slice_type, SliceType::Sp | SliceType::Si)) {
        return Err(never("SP and SI slices"));
    }
    // What is on the GPU of what the stream still has.
    let there: Vec<_> = picture.refs.iter().filter(|r| !r.non_existing && there(r.id)).cloned().collect();
    let used: Vec<u32> = picture.slices.iter().flat_map(|s| s.ref_lists.iter().flatten().flatten()).map(|r| picture.refs[usize::from(r.index)].id).collect();
    if used.iter().any(|id| there.iter().all(|r| r.id != *id)) {
        return Err(Fault::Gone("a reference is not on the GPU".into()));
    }
    // If the lists do not come out like ours the picture would have been wrong, and then the GPU
    // gets only what is used.
    let same = |refs: &[RefFrame]| {
        let name = |refs: &[RefFrame], entry: &Option<RefPic>| entry.map(|r| (refs[usize::from(r.index)].id, r.part));
        picture.slices.iter().all(|slice| {
            let theirs = lists_from(&slice.header, &picture.sps, picture.id, picture.poc, refs);
            theirs.iter().zip(&slice.ref_lists).all(|(a, b)| a.iter().map(|e| name(refs, e)).eq(b.iter().map(|e| name(&picture.refs, e))))
        })
    };
    let refs = if same(&there) {
        there
    } else {
        let few: Vec<_> = there.into_iter().filter(|r| used.contains(&r.id)).collect();
        if !same(&few) {
            return Err(never("reference lists that the GPU can't be given"));
        }
        few
    };
    let mixed = |r: &RefFrame| [Mark::Long, Mark::Short].iter().all(|mark| r.fields.iter().any(|f| f.mark == *mark));
    if refs.iter().any(mixed) {
        return Err(never("a picture that is both a short and a long reference"));
    }
    Ok(refs)
}
