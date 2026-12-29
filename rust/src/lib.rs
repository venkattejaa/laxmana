//! Laxmana: a personal assistant that runs on your computer. docs/design.md explains how the parts work together.

pub mod brain;
pub mod bus;
#[cfg(test)]
mod chats;
pub mod check;
pub mod clock;
pub mod config;
pub mod connect;
pub mod engine;
pub mod gate;
pub mod gguf;
pub mod ledger;
pub mod model;
pub mod phones;
pub mod pictures;
pub mod proof;
pub mod research;
pub mod route;
pub mod safe;
pub mod server;
pub mod services;
pub mod shelf;
pub mod store;
pub mod tools;
pub mod updates;
pub mod vault;
pub mod voice;
pub mod work;
