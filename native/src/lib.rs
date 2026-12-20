#![forbid(unsafe_code)]
//! Async inference routing. The caller supplies trusted adapters and validation.

use serde_json::{Map, Value};
use std::{
    collections::HashSet,
    future::Future,
    panic::{AssertUnwindSafe, catch_unwind},
    pin::Pin,
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::{sync::Semaphore, task::JoinHandle, time::Instant};

mod strict_json;

pub type Output = Map<String, Value>;
pub type Reply = Result<String, ProviderError>;
pub type AdapterFuture = Pin<Box<dyn Future<Output = Reply> + Send + 'static>>;
pub type Adapter = Arc<dyn Fn(Arc<str>) -> AdapterFuture + Send + Sync>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Code {
    Accepted,
    Unavailable,
    RateLimited,
    TimedOut,
    Invalid,
    Refused,
    Denied,
    Internal,
    Busy,
    Cooldown,
    Deadline,
    Exhausted,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ProviderError {
    Unavailable,
    RateLimited { retry_after: Duration },
    Invalid,
    Refused,
    Denied,
}

pub struct Route {
    pub name: String,
    pub contracts: HashSet<String>,
    pub call: Adapter,
    pub timeout: Duration,
    pub capacity: usize,
}

struct State {
    route: Route,
    capacity: Arc<Semaphore>,
    ready_at: Arc<Mutex<Option<Instant>>>,
}

pub struct Router {
    routes: Vec<State>,
    max_output_bytes: usize,
}

pub struct Request<'a> {
    pub prompt: Arc<str>,
    pub contract: &'a str,
    pub allowed: &'a HashSet<String>,
    pub budget: Duration,
    pub max_attempts: usize,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Attempt {
    pub route: String,
    pub code: Code,
    pub elapsed: Duration,
    pub dispatched: bool,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Outcome {
    pub code: Code,
    pub value: Option<Output>,
    pub attempts: Vec<Attempt>,
}

struct AbortOnDrop<T>(JoinHandle<T>);

impl<T> Drop for AbortOnDrop<T> {
    fn drop(&mut self) {
        self.0.abort();
    }
}

fn terminal(code: Code) -> bool {
    matches!(code, Code::Refused | Code::Denied | Code::Internal)
}

fn provider_code(error: ProviderError) -> Code {
    match error {
        ProviderError::Unavailable => Code::Unavailable,
        ProviderError::RateLimited { .. } => Code::RateLimited,
        ProviderError::Invalid => Code::Invalid,
        ProviderError::Refused => Code::Refused,
        ProviderError::Denied => Code::Denied,
    }
}

impl Router {
    pub fn new(routes: Vec<Route>, max_output_bytes: usize) -> Result<Self, &'static str> {
        let mut unique = HashSet::new();
        if max_output_bytes == 0 {
            return Err("output limit must be positive");
        }
        for route in &routes {
            if route.name.is_empty()
                || !unique.insert(&route.name)
                || route.contracts.is_empty()
                || route.timeout.is_zero()
                || !(1..=Semaphore::MAX_PERMITS).contains(&route.capacity)
            {
                return Err("invalid or duplicate route");
            }
        }
        Ok(Self {
            routes: routes
                .into_iter()
                .map(|route| State {
                    capacity: Arc::new(Semaphore::new(route.capacity)),
                    ready_at: Arc::new(Mutex::new(None)),
                    route,
                })
                .collect(),
            max_output_bytes,
        })
    }

    pub async fn run<F>(&self, req: Request<'_>, accept: F) -> Outcome
    where
        F: Fn(&Output) -> bool,
    {
        let started = Instant::now();
        let Some(deadline) = started.checked_add(req.budget) else {
            return Outcome {
                code: Code::Deadline,
                value: None,
                attempts: Vec::new(),
            };
        };
        let mut attempts = Vec::new();
        let mut dispatched = 0;

        for state in &self.routes {
            let route = &state.route;
            let now = Instant::now();
            if now >= deadline || dispatched >= req.max_attempts {
                break;
            }
            if !req.allowed.contains(&route.name) || !route.contracts.contains(req.contract) {
                continue;
            }

            let skip = |code| Attempt {
                route: route.name.clone(),
                code,
                elapsed: Duration::ZERO,
                dispatched: false,
            };
            let permit = {
                let ready_at = state.ready_at.lock().expect("cooldown lock");
                if ready_at.is_some_and(|until| now < until) {
                    attempts.push(skip(Code::Cooldown));
                    continue;
                }
                let Ok(permit) = Arc::clone(&state.capacity).try_acquire_owned() else {
                    attempts.push(skip(Code::Busy));
                    continue;
                };
                permit
            };
            let attempt_deadline = now
                .checked_add(route.timeout)
                .unwrap_or(deadline)
                .min(deadline);
            let adapter = Arc::clone(&route.call);
            let prompt = Arc::clone(&req.prompt);
            let ready = Arc::clone(&state.ready_at);
            let mut task = AbortOnDrop(tokio::spawn(async move {
                let _permit = permit;
                if Instant::now() >= attempt_deadline {
                    return (Instant::now(), Err(ProviderError::Unavailable));
                }
                let reply = adapter(prompt).await;
                let completed = Instant::now();
                if let Err(ProviderError::RateLimited { retry_after }) = reply {
                    let capped = retry_after.min(Duration::from_secs(86_400));
                    if let Some(until) = completed.checked_add(capped) {
                        let mut state = ready.lock().expect("cooldown lock");
                        *state = Some(state.map_or(until, |old| old.max(until)));
                    }
                }
                (completed, reply)
            }));
            dispatched += 1;

            // Read an already-ready outcome before treating a simultaneous timer as the result.
            let completed = tokio::select! {
                biased;
                reply = &mut task.0 => Some(reply),
                _ = tokio::time::sleep_until(attempt_deadline) => None,
            };
            drop(task);

            let (code, value) = match completed {
                None => (Code::TimedOut, None),
                Some(Err(_)) => (Code::Internal, None),
                Some(Ok((finished, Err(error)))) => {
                    let code = provider_code(error);
                    (
                        if finished >= attempt_deadline && !terminal(code) {
                            Code::TimedOut
                        } else {
                            code
                        },
                        None,
                    )
                }
                Some(Ok((finished, Ok(_)))) if finished >= attempt_deadline => {
                    (Code::TimedOut, None)
                }
                Some(Ok((_, Ok(_)))) if Instant::now() >= deadline => (Code::Deadline, None),
                Some(Ok((_, Ok(raw)))) => match strict_json::object(&raw, self.max_output_bytes) {
                    Some(value) => match catch_unwind(AssertUnwindSafe(|| accept(&value))) {
                        Ok(true) => (Code::Accepted, Some(value)),
                        Ok(false) => (Code::Invalid, None),
                        Err(_) => (Code::Internal, None),
                    },
                    None => (Code::Invalid, None),
                },
            };

            attempts.push(Attempt {
                route: route.name.clone(),
                code,
                elapsed: now.elapsed(),
                dispatched: true,
            });
            if Instant::now() >= deadline {
                return Outcome {
                    code: Code::Deadline,
                    value: None,
                    attempts,
                };
            }
            if code == Code::Accepted || terminal(code) {
                return Outcome {
                    code,
                    value,
                    attempts,
                };
            }
        }

        let code = if Instant::now() >= deadline {
            Code::Deadline
        } else {
            Code::Exhausted
        };
        Outcome {
            code,
            value: None,
            attempts,
        }
    }
}
