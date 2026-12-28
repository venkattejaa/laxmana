//! The models that Laxmana runs itself: a short list to download, and model files that are already on this computer.
//!
//! A download starts only when the owner presses the button. It asks huggingface.co for one exact version of each file, and the file is
//! used only if its SHA-256 is the one written here. The model in the chat has no tool for any of this, and no phone can do it.

use std::path::Path;

use crate::config::Settings;

const GB: u64 = 1_000_000_000;
/// A model file below this has about 3 billion parameters or fewer.
const SMALL: u64 = 2 * GB;

pub struct File {
    pub name: &'static str,
    pub size: u64,
    pub sha256: &'static str,
}

pub struct Ready {
    pub id: &'static str,
    pub name: &'static str,
    pub about: &'static str,
    /// MB of a graphics card, or of a Mac, that hold all of it.
    pub memory: u64,
    pub repo: &'static str,
    pub revision: &'static str,
    /// The model, and the part that looks at pictures.
    pub files: [File; 2],
}

/// All by Qwen, under the Apache 2.0 licence, in the form that Unsloth made for llama.cpp. From small to big.
pub const MODELS: &[Ready] = &[
    Ready { id: "qwen3.5-2b", name: "Qwen 3.5 2B", about: "Small and quick. For older computers.", memory: 4_000, repo: "unsloth/Qwen3.5-2B-GGUF", revision: "f6d5376be1edb4d416d56da11e5397a961aca8ae", files: [
        File { name: "Qwen3.5-2B-Q4_K_M.gguf", size: 1_280_835_840, sha256: "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223" },
        File { name: "mmproj-F16.gguf", size: 668_227_264, sha256: "7035e9cb8d7c6a9681d07eef9a364783e86ea4cd73faab2eabb4f43a101830c7" }] },
    Ready { id: "qwen3.5-4b", name: "Qwen 3.5 4B", about: "Understands more, and still quick on most graphics cards.", memory: 6_000, repo: "unsloth/Qwen3.5-4B-GGUF", revision: "e87f176479d0855a907a41277aca2f8ee7a09523", files: [
        File { name: "Qwen3.5-4B-Q4_K_M.gguf", size: 2_740_937_888, sha256: "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4" },
        File { name: "mmproj-F16.gguf", size: 672_423_616, sha256: "cd88edcf8d031894960bb0c9c5b9b7e1fea6ebee02b9f7ce925a00d12891f864" }] },
    Ready { id: "qwen3.5-9b", name: "Qwen 3.5 9B", about: "The best answers of the three. For a strong graphics card, or a Mac with 24 GB or more.", memory: 11_500, repo: "unsloth/Qwen3.5-9B-GGUF", revision: "3885219b6810b007914f3a7950a8d1b469d598a5", files: [
        File { name: "Qwen3.5-9B-Q4_K_M.gguf", size: 5_680_522_464, sha256: "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8" },
        File { name: "mmproj-F16.gguf", size: 918_166_080, sha256: "f70dc3509053962b0d0d3ee8a7eacebf5d60aa560cad78254ae8698516ae029f" }] },
];

pub fn ready(id: &str) -> Option<&'static Ready> {
    MODELS.iter().find(|m| m.id == id)
}

pub fn title(s: &Settings, id: &str) -> String {
    match (ready(id), s.own_models.get(id)) {
        (Some(m), _) => m.name.into(),
        (None, Some(path)) => Path::new(path).file_stem().map_or(id.into(), |n| n.to_string_lossy().into_owned()),
        (None, None) => id.into(),
    }
}

/// Too small to choose well between looking at a picture and using a tool.
pub fn small(s: &Settings, id: &str) -> bool {
    match ready(id) {
        Some(m) => m.files[0].size < SMALL,
        None => s.own_models.get(id).and_then(|p| std::fs::metadata(p).ok()).is_some_and(|m| m.len() < SMALL),
    }
}
