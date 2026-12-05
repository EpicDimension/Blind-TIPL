use core::fmt;

/// Deterministic 128-bit structural hash of a canonical `RegionIr`.
/// Independent of `(PID, Limits)` so distinct encodings of the same tree share everything.
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct IrHash(pub [u8; 16]);

impl IrHash {
    #[must_use]
    pub fn to_hex(self) -> String {
        let mut s = String::with_capacity(32);
        for b in self.0 {
            use core::fmt::Write;
            let _ = write!(s, "{b:02x}");
        }
        s
    }
}

impl fmt::Debug for IrHash {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "IrHash({})", self.to_hex())
    }
}

impl fmt::Display for IrHash {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.to_hex())
    }
}

/// Fast deterministic two-lane 128-bit hasher (FNV-1a + SplitMix64 mixing).
#[derive(Clone, Debug)]
pub struct Hasher128 {
    h1: u64,
    h2: u64,
}

impl Default for Hasher128 {
    fn default() -> Self {
        Self::new()
    }
}

impl Hasher128 {
    #[must_use]
    pub const fn new() -> Self {
        Self {
            h1: 0xcbf2_9ce4_8422_2325,
            h2: 0x9e37_79b9_7f4a_7c15,
        }
    }

    #[inline]
    pub fn write_u8(&mut self, v: u8) {
        self.h1 ^= v as u64;
        self.h1 = self.h1.wrapping_mul(0x0100_0000_01b3);
        self.h2 = self
            .h2
            .wrapping_add((v as u64).wrapping_mul(0xbf58_476d_1ce4_e5b9));
        self.h2 = self.h2.rotate_left(13);
    }

    #[inline]
    pub fn write_u32(&mut self, v: u32) {
        self.write_bytes(&v.to_le_bytes());
    }

    #[inline]
    pub fn write_u64(&mut self, v: u64) {
        self.write_bytes(&v.to_le_bytes());
    }

    #[inline]
    pub fn write_bytes(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.write_u8(b);
        }
    }

    #[must_use]
    pub fn finish(self) -> IrHash {
        let mut a = self.h1 ^ (self.h2 >> 17);
        a = (a ^ (a >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        a = (a ^ (a >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        a ^= a >> 31;

        let mut b = self.h2 ^ (self.h1 >> 19);
        b = (b ^ (b >> 30)).wrapping_mul(0x94d0_49bb_1331_11eb);
        b = (b ^ (b >> 27)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        b ^= b >> 31;

        let mut out = [0u8; 16];
        out[..8].copy_from_slice(&a.to_le_bytes());
        out[8..].copy_from_slice(&b.to_le_bytes());
        IrHash(out)
    }
}
