use petit_lapin_inference_native::{
    AdapterFuture, Code, Output, ProviderError, Request, Route, Router,
};
use std::{
    collections::HashSet,
    future::pending,
    sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    },
    time::Duration,
};

fn ms(value: u64) -> Duration {
    Duration::from_millis(value)
}

fn names(items: &[&str]) -> HashSet<String> {
    items.iter().map(|item| (*item).to_owned()).collect()
}

fn route(name: &str, call: impl Fn(Arc<str>) -> AdapterFuture + Send + Sync + 'static) -> Route {
    Route {
        name: name.to_owned(),
        contracts: names(&["invoice.v1"]),
        call: Arc::new(call),
        timeout: ms(40),
        capacity: 1,
    }
}

fn request(allowed: &HashSet<String>, budget: u64) -> Request<'_> {
    Request {
        prompt: "synthetic invoice".into(),
        contract: "invoice.v1",
        allowed,
        budget: ms(budget),
        max_attempts: 2,
    }
}

fn accepts(result: &Output) -> bool {
    result.len() == 1 && result.get("cents").and_then(|value| value.as_i64()) == Some(840_000)
}

fn good(_: Arc<str>) -> AdapterFuture {
    Box::pin(async { Ok(r#"{"cents":840000}"#.into()) })
}

#[tokio::test(start_paused = true)]
async fn timeout_falls_back_and_overall_deadline_never_expands() {
    let primary = route("primary", |_| Box::pin(pending()));
    let router = Router::new(vec![primary, route("backup", good)], 1024).unwrap();
    let allowed = names(&["primary", "backup"]);
    let recovered = router.run(request(&allowed, 100), accepts).await;
    assert_eq!(recovered.code, Code::Accepted);
    assert_eq!(
        recovered
            .attempts
            .iter()
            .map(|a| a.code)
            .collect::<Vec<_>>(),
        [Code::TimedOut, Code::Accepted]
    );

    let stopped = router.run(request(&allowed, 10), accepts).await;
    assert_eq!(stopped.code, Code::Deadline);
    assert_eq!(stopped.attempts.len(), 1);
    assert!(stopped.value.is_none());
}

#[tokio::test(start_paused = true)]
async fn only_authorized_routes_and_matching_contracts_execute() {
    let count = Arc::new(AtomicUsize::new(0));
    let observed = Arc::clone(&count);
    let invalid = move |p| {
        observed.fetch_add(1, Ordering::Relaxed);
        good(p)
    };
    let mut incompatible = route("primary", invalid.clone());
    incompatible.contracts = names(&["another"]);
    let r = Router::new(vec![incompatible, route("backup", invalid)], 1024).unwrap();
    let out = r.run(request(&names(&["primary"]), 100), accepts).await;
    assert_eq!(out.code, Code::Exhausted);
    assert_eq!(count.load(Ordering::Relaxed), 0);
}

#[tokio::test(start_paused = true)]
async fn ambiguity_and_invalid_outputs_do_not_pass() {
    for raw in [
        r#"{"cents":840000,"cents":840000}"#,
        r#"{"cents":840000,"x":[{"a":1,"a":2}]}"#,
        r#"{"cents":1e900}"#,
        r#"{"cents":840000.0}"#,
        r#"{"cents":1}"#,
    ] {
        let r = Router::new(
            vec![
                route("primary", move |_| Box::pin(async move { Ok(raw.into()) })),
                route("backup", good),
            ],
            1024,
        )
        .unwrap();
        let out = r
            .run(request(&names(&["primary", "backup"]), 100), accepts)
            .await;
        assert_eq!(out.code, Code::Accepted);
        assert_eq!(out.attempts[0].code, Code::Invalid);
        assert_eq!(out.attempts[1].route, "backup");
    }
}

#[tokio::test(start_paused = true)]
async fn terminal_provider_responses_stop_without_fallback() {
    for (error, code) in [
        (ProviderError::Refused, Code::Refused),
        (ProviderError::Denied, Code::Denied),
    ] {
        let primary = route("primary", move |_| Box::pin(async move { Err(error) }));
        let r = Router::new(vec![primary, route("backup", good)], 1024).unwrap();
        let out = r
            .run(request(&names(&["primary", "backup"]), 100), accepts)
            .await;
        assert_eq!(out.code, code);
        assert_eq!(out.attempts.len(), 1);
        assert!(out.value.is_none());
    }
}

#[tokio::test(start_paused = true)]
async fn rate_limited_route_cools_down_and_can_recover() {
    let primary = route("primary", |_| {
        Box::pin(async {
            Err(ProviderError::RateLimited {
                retry_after: ms(200),
            })
        })
    });
    let r = Router::new(vec![primary, route("backup", good)], 1024).unwrap();
    let allowed = names(&["primary", "backup"]);
    assert_eq!(
        r.run(request(&allowed, 100), accepts).await.attempts[0].code,
        Code::RateLimited
    );
    let next = r.run(request(&allowed, 100), accepts).await;
    assert_eq!(
        (next.attempts[0].code, next.attempts[0].dispatched),
        (Code::Cooldown, false)
    );
    tokio::time::advance(ms(200)).await;
    assert_eq!(
        r.run(request(&allowed, 100), accepts).await.attempts[0].code,
        Code::RateLimited
    );
}

#[tokio::test(start_paused = true)]
async fn demand_in_excess_of_capacity_does_not_queue() {
    let started = Arc::new(tokio::sync::Notify::new());
    let release = Arc::new(tokio::sync::Notify::new());
    let (adapter_started, adapter_release) = (Arc::clone(&started), Arc::clone(&release));
    let r = Arc::new(
        Router::new(
            vec![route("primary", move |_| {
                let (started, release) =
                    (Arc::clone(&adapter_started), Arc::clone(&adapter_release));
                Box::pin(async move {
                    started.notify_one();
                    release.notified().await;
                    good("".into()).await
                })
            })],
            1024,
        )
        .unwrap(),
    );
    let other = Arc::clone(&r);
    let first =
        tokio::spawn(async move { other.run(request(&names(&["primary"]), 100), accepts).await });
    started.notified().await;
    let burst = r.run(request(&names(&["primary"]), 100), accepts).await;
    assert_eq!(
        (burst.attempts[0].code, burst.attempts[0].dispatched),
        (Code::Busy, false)
    );
    release.notify_one();
    assert_eq!(first.await.unwrap().code, Code::Accepted);
}
