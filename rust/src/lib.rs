//! Laxmana: a personal assistant that runs on your computer. docs/design.md explains how the parts work together.

pub mod bus;
#[cfg(test)]
mod chats;
pub mod check;
pub mod config;
pub mod gate;
pub mod ledger;
pub mod model;
pub mod research;
pub mod route;
pub mod safe;
pub mod store;
pub mod tools;
pub mod vault;
pub mod work;
