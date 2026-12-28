//! Pictures in a chat. A video comes as several pictures with their times, because most models can't take a whole one.

/// Bytes. The page and the phone make pictures much smaller than this before they send them.
pub const LARGEST: usize = 5_000_000;
/// Pictures in one message.
pub const MOST: usize = 16;
const LONGEST_SIDE: u32 = 8000;

fn number(data: &[u8], at: usize, bytes: usize) -> Option<u32> {
    Some(data.get(at..at + bytes)?.iter().fold(0, |n, b| n << 8 | u32::from(*b)))
}

fn png(data: &[u8]) -> Option<(u32, u32)> {
    Some((number(data, 16, 4)?, number(data, 20, 4)?))
}

fn jpeg(data: &[u8]) -> Option<(u32, u32)> {
    let mut at = 2;
    while *data.get(at)? == 0xff {
        let kind = *data.get(at + 1)?;
        if (0xc0..=0xcf).contains(&kind) && ![0xc4, 0xc8, 0xcc].contains(&kind) { // the block that holds the size
            return Some((number(data, at + 7, 2)?, number(data, at + 5, 2)?));
        }
        at += if kind == 0xff { 1 } else { 2 + number(data, at + 2, 2)? as usize };
    }
    None
}

/// The type of a JPEG or PNG, which every model that sees pictures can read, and a guess at the tokens it takes.
pub fn check(data: &[u8]) -> Result<(&'static str, i64), String> {
    let (mime, size) = if data.starts_with(b"\x89PNG\r\n\x1a\n") {
        ("image/png", png(data))
    } else if data.starts_with(b"\xff\xd8\xff") {
        ("image/jpeg", jpeg(data))
    } else {
        return Err("send a JPEG or PNG picture".into());
    };
    match size {
        Some((w, h)) if (1..=LONGEST_SIDE).contains(&w) && (1..=LONGEST_SIDE).contains(&h) => Ok((mime, i64::from(w * h / 1000).max(100))),
        _ => Err("this picture is damaged or too large".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sizes_are_read_and_damaged_ones_refused() {
        let mut png = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\x03\xe8\0\0\x02\x58".to_vec();
        assert_eq!(check(&png).unwrap(), ("image/png", 600));
        png[16] = 0xff;
        assert!(check(&png).is_err());
        let jpeg = b"\xff\xd8\xff\xe0\0\x04ab\xff\xc0\0\x11\x08\x02\x58\x03\xe8\x03";
        assert_eq!(check(jpeg).unwrap(), ("image/jpeg", 600));
        for bad in [&b"\xff\xd8\xff"[..], b"\xff\xd8\xff\xe0\xff\xff", b"\xff\xd8\xff\xe0\0\0\xff\xe0\0\0", b"\x89PNG\r\n\x1a\n", b"GIF89a", b""] {
            assert!(check(bad).is_err());
        }
    }
}
