//! Reads the start of a model file, to find a stop sign that the file forgot to name.
//!
//! GLM models end every call for a tool with <|observation|>, which means "now tell me the result". Some of their files on the internet
//! don't say that this ends the answer. llama.cpp then lets the model go on, and it writes a result of its own: a processor, a battery and
//! files that do not exist. The file may come from anybody. If something in it does not look right, nothing is added, and llama.cpp decides.

use std::io::{BufReader, Read, Seek};
use std::path::Path;

const SIGN: &[u8] = b"<|observation|>";
const START: u64 = 200 << 20; // bytes. The start of GLM's files has about 10 million
const TEXT: u32 = 8;
const LIST: u32 = 9;

struct Start<R> {
    from: R,
    at: u64,
}

impl<R: Read + Seek> Start<R> {
    fn bytes(&mut self, n: u64) -> Option<Vec<u8>> {
        self.at = self.at.checked_add(n).filter(|a| *a <= START)?;
        let mut b = vec![0; n as usize];
        self.from.read_exact(&mut b).ok()?;
        Some(b)
    }
    fn skip(&mut self, n: u64) -> Option<()> {
        self.at = self.at.checked_add(n).filter(|a| *a <= START)?;
        self.from.seek_relative(n as i64).ok()
    }
    fn short(&mut self) -> Option<u32> {
        Some(u32::from_le_bytes(self.bytes(4)?.try_into().ok()?))
    }
    fn long(&mut self) -> Option<u64> {
        Some(u64::from_le_bytes(self.bytes(8)?.try_into().ok()?))
    }
    fn text(&mut self) -> Option<Vec<u8>> {
        let n = self.long()?;
        self.bytes(n)
    }
}

/// Bytes of each kind of number.
fn size(kind: u32) -> Option<u64> {
    Some(match kind {
        0 | 1 | 7 => 1,
        2 | 3 => 2,
        4..=6 => 4,
        10..=12 => 8,
        _ => return None,
    })
}

/// The number of SIGN among the model's words, if the model uses it and the file does not say that it ends an answer.
pub fn forgotten_sign(model: &Path) -> Option<u64> {
    look(BufReader::with_capacity(1 << 16, std::fs::File::open(model).ok()?))
}

fn look(from: impl Read + Seek) -> Option<u64> {
    let mut f = Start { from, at: 0 };
    if f.bytes(4)? != b"GGUF" || !matches!(f.short()?, 2 | 3) {
        return None;
    }
    f.long()?; // how many tables of numbers follow later
    let (mut place, mut used) = (None, false);
    for _ in 0..f.long()? {
        let (name, kind) = (f.text()?, f.short()?);
        if name == b"tokenizer.ggml.eom_token_id" {
            return None;
        }
        match kind {
            TEXT => {
                let value = f.text()?;
                used |= name.starts_with(b"tokenizer.chat_template") && value.windows(SIGN.len()).any(|w| w == SIGN);
            }
            LIST => {
                let (inner, count) = (f.short()?, f.long()?);
                if inner == TEXT {
                    for i in 0..count {
                        if f.text()? == SIGN && name == b"tokenizer.ggml.tokens" {
                            place = Some(i);
                        }
                    }
                } else {
                    f.skip(size(inner)?.checked_mul(count)?)?;
                }
            }
            kind => f.skip(size(kind)?)?,
        }
    }
    place.filter(|_| used)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    fn text(t: &str) -> Vec<u8> {
        [&(t.len() as u64).to_le_bytes()[..], t.as_bytes()].concat()
    }

    fn file(entries: &[Vec<u8>]) -> Vec<u8> {
        [&b"GGUF"[..], &3u32.to_le_bytes(), &0u64.to_le_bytes(), &(entries.len() as u64).to_le_bytes(), &entries.concat()].concat()
    }

    fn words(list: &[&str]) -> Vec<u8> {
        [text("tokenizer.ggml.tokens"), LIST.to_le_bytes().into(), TEXT.to_le_bytes().into(), (list.len() as u64).to_le_bytes().into(), list.iter().flat_map(|w| text(w)).collect()].concat()
    }

    fn template(t: &str) -> Vec<u8> {
        [text("tokenizer.chat_template"), TEXT.to_le_bytes().into(), text(t)].concat()
    }

    /// Reads only the start of the file. LAXMANA_TEST_GGUF is a real model.
    #[test]
    #[ignore = "needs a model file"]
    fn a_real_file() {
        let start = std::time::Instant::now();
        println!("sign {:?} after {} ms", forgotten_sign(Path::new(&std::env::var("LAXMANA_TEST_GGUF").unwrap())), start.elapsed().as_millis());
    }

    #[test]
    fn a_forgotten_sign_is_found() {
        let numbers = [text("x.list"), LIST.to_le_bytes().into(), 5u32.to_le_bytes().into(), 3u64.to_le_bytes().into(), vec![0; 12]].concat();
        let (all, uses) = (words(&["a", "<|observation|>", "b"]), template("{{ '<|observation|>' }}"));
        assert_eq!(look(Cursor::new(file(&[numbers, all.clone(), uses.clone()]))), Some(1));
        assert_eq!(look(Cursor::new(file(&[all.clone(), template("plain")]))), None, "not used");
        let named = [text("tokenizer.ggml.eom_token_id"), 4u32.to_le_bytes().into(), 7u32.to_le_bytes().into()].concat();
        assert_eq!(look(Cursor::new(file(&[all.clone(), uses.clone(), named]))), None, "the file names it");
        let good = file(&[all, uses]);
        for cut in [0, 3, 10, 30, good.len() - 1] {
            assert_eq!(look(Cursor::new(&good[..cut])), None);
        }
        let huge = [&b"GGUF"[..], &3u32.to_le_bytes(), &0u64.to_le_bytes(), &1u64.to_le_bytes(), &u64::MAX.to_le_bytes()].concat();
        assert_eq!(look(Cursor::new(huge)), None);
    }
}
