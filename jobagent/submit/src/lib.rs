//! Library surface for the jobagent submission engine.
//!
//! Exposes the real CDP driver (`engine::Driver`) and appliers so the binary
//! (`main.rs`) and integration tests share the same compiled units.

pub mod appliers;
pub mod engine;
pub mod model;

pub use model::{ResultStatus, SubmitRequest, SubmitResult};