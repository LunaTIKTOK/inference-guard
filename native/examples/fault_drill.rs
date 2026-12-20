use petit_lapin_inference_native::{AdapterFuture, Code, Request, Route, Router};
use std::{collections::HashSet, future::pending, sync::Arc, time::Duration};

fn names(items: &[&str]) -> HashSet<String> {
    items.iter().map(|item| (*item).to_owned()).collect()
}

fn route(name: &str, call: impl Fn(Arc<str>) -> AdapterFuture + Send + Sync + 'static) -> Route {
    Route {
        name: name.into(),
        contracts: names(&["invoice.v1"]),
        call: Arc::new(call),
        timeout: Duration::from_millis(50),
        capacity: 1,
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let router = Router::new(
        vec![
            route("primary", |_| Box::pin(pending())),
            route("secondary", |_| {
                Box::pin(async { Ok(r#"{"cents":840000}"#.into()) })
            }),
        ],
        4096,
    )
    .expect("valid routes");
    let allowed = names(&["primary", "secondary"]);
    let outcome = router
        .run(
            Request {
                prompt: "synthetic invoice".into(),
                contract: "invoice.v1",
                allowed: &allowed,
                budget: Duration::from_millis(250),
                max_attempts: 2,
            },
            |value| {
                value.len() == 1 && value.get("cents").and_then(|c| c.as_i64()) == Some(840_000)
            },
        )
        .await;
    println!("{outcome:?}");
    assert_eq!(outcome.code, Code::Accepted);
    assert_eq!(outcome.attempts[0].code, Code::TimedOut);
}
