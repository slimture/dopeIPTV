//! The values in commands (Adobe's AMF 0). What arrives may be broken.

#[derive(Debug, Clone, PartialEq)]
pub enum Value {
    Number(f64),
    Bool(bool),
    Text(String),
    Object(Vec<(String, Value)>),
    List(Vec<Value>),
    Null,
}

/// No real server goes deeper or has more than this.
const DEEP: usize = 8;
const MOST: usize = 1000;

impl Value {
    pub fn text(text: &str) -> Self {
        Self::Text(text.to_owned())
    }

    pub fn get(&self, name: &str) -> Option<&Self> {
        let Self::Object(fields) = self else { return None };
        fields.iter().find(|f| f.0 == name).map(|f| &f.1)
    }

    pub fn str(&self) -> Option<&str> {
        if let Self::Text(text) = self { Some(text) } else { None }
    }

    pub fn number(&self) -> Option<f64> {
        if let Self::Number(number) = self { Some(*number) } else { None }
    }

    pub fn write(&self, out: &mut Vec<u8>) {
        match self {
            Self::Number(number) => {
                out.push(0);
                out.extend(number.to_be_bytes());
            }
            Self::Bool(on) => out.extend([1, u8::from(*on)]),
            Self::Text(text) if text.len() > 0xffff => {
                out.push(12);
                out.extend((text.len() as u32).to_be_bytes());
                out.extend_from_slice(text.as_bytes());
            }
            Self::Text(text) => {
                out.push(2);
                name(text, out);
            }
            Self::Object(fields) => {
                out.push(3);
                for (key, value) in fields {
                    name(key, out);
                    value.write(out);
                }
                out.extend([0, 0, 9]);
            }
            Self::List(all) => {
                out.push(10);
                out.extend((all.len() as u32).to_be_bytes());
                all.iter().for_each(|v| v.write(out));
            }
            Self::Null => out.push(5),
        }
    }
}

fn name(text: &str, out: &mut Vec<u8>) {
    out.extend((text.len() as u16).to_be_bytes());
    out.extend_from_slice(text.as_bytes());
}

fn take<'a>(d: &mut &'a [u8], count: usize) -> Option<&'a [u8]> {
    let (this, rest) = d.split_at_checked(count)?;
    *d = rest;
    Some(this)
}

fn length(d: &mut &[u8], bytes: usize) -> Option<usize> {
    Some(take(d, bytes)?.iter().fold(0, |sum, b| sum << 8 | usize::from(*b)))
}

fn string(d: &mut &[u8], bytes: usize) -> Option<String> {
    let count = length(d, bytes)?;
    Some(String::from_utf8_lossy(take(d, count)?).into_owned())
}

fn value(d: &mut &[u8], deep: usize, left: &mut usize) -> Option<Value> {
    *left = left.checked_sub(1)?;
    if deep > DEEP {
        return None;
    }
    Some(match take(d, 1)?[0] {
        0 => Value::Number(f64::from_be_bytes(take(d, 8)?.try_into().ok()?)),
        1 => Value::Bool(take(d, 1)?[0] != 0),
        2 => Value::Text(string(d, 2)?),
        12 | 15 => Value::Text(string(d, 4)?),
        kind @ (3 | 8 | 16) => {
            match kind {
                8 => drop(take(d, 4)?), // How many there are. The end is noticed anyway.
                16 => drop(string(d, 2)?),
                _ => {}
            }
            let mut fields = Vec::new();
            loop {
                let key = string(d, 2)?;
                if key.is_empty() && d.first() == Some(&9) {
                    take(d, 1)?;
                    break Value::Object(fields);
                }
                fields.push((key, value(d, deep + 1, left)?));
            }
        }
        10 => {
            let count = length(d, 4)?;
            Value::List((0..count).map(|_| value(d, deep + 1, left)).collect::<Option<_>>()?)
        }
        11 => {
            take(d, 10)?;
            Value::Null
        }
        5 | 6 | 13 => Value::Null,
        7 => {
            take(d, 2)?;
            Value::Null
        }
        _ => return None,
    })
}

/// Everything that can be read.
pub fn read(mut d: &[u8]) -> Vec<Value> {
    let mut left = MOST;
    std::iter::from_fn(|| value(&mut d, 0, &mut left)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fram_och_tillbaka() {
        let all = [
            Value::text("connect"),
            Value::Number(1.5),
            Value::Object(vec![("app".into(), Value::text("live")), ("på".into(), Value::Bool(true)), ("mer".into(), Value::Object(vec![]))]),
            Value::List(vec![Value::text("hvc1"), Value::Null]),
            Value::Text("å".repeat(40_000)),
        ];
        let mut data = Vec::new();
        all.iter().for_each(|v| v.write(&mut data));
        assert_eq!(read(&data), all);
        (0..200).for_each(|end| drop(read(&data[..end])));
        // A list inside itself, and one that says it is four billion long.
        assert_eq!(read(&[10, 0, 0, 0, 1].repeat(1000)), []);
        assert_eq!(read(&[10, 255, 255, 255, 255, 5]), []);
        assert_eq!(all[2].get("app").and_then(Value::str), Some("live"));
    }
}
