// Test fixture only: blocking local TCP with a bounded read, no production HTTP adapter.
use petit_lapin_inference_native::{Code, ProviderError, Request, Route, Router};
use serde_json::Value;
use std::{
    collections::HashSet,
    io::{Read, Write},
    net::{Ipv4Addr, SocketAddrV4, TcpStream},
    sync::Arc,
    time::Duration,
};

fn names(values: &[&str]) -> HashSet<String> {
    values.iter().map(ToString::to_string).collect()
}

fn fixture_call(port: u16, path: &str) -> Result<String, ProviderError> {
    let addr = SocketAddrV4::new(Ipv4Addr::LOCALHOST, port);
    let offline = |_| ProviderError::Unavailable;
    let mut conn =
        TcpStream::connect_timeout(&addr.into(), Duration::from_secs(1)).map_err(offline)?;
    conn.set_read_timeout(Some(Duration::from_secs(2)))
        .map_err(offline)?;
    conn.set_write_timeout(Some(Duration::from_secs(1)))
        .map_err(offline)?;
    let body = r#"{"model":"fixture","messages":[{"role":"user","content":"synthetic"}],"stream":false,"response_format":{"type":"json_object"}}"#;
    write!(conn, "POST {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{body}", body.len()).map_err(offline)?;
    let mut raw = String::new();
    conn.take(4097).read_to_string(&mut raw).map_err(offline)?;
    if raw.len() > 4096 {
        return Err(ProviderError::Invalid);
    }
    let (head, data) = raw.split_once("\r\n\r\n").ok_or(ProviderError::Invalid)?;
    if head.starts_with("HTTP/1.1 429 ") {
        return Err(ProviderError::RateLimited {
            retry_after: Duration::from_secs(1),
        });
    }
    if head.starts_with("HTTP/1.1 503 ") {
        return Err(ProviderError::Unavailable);
    }
    if !head.starts_with("HTTP/1.1 200 ") {
        return Err(ProviderError::Denied);
    }
    let envelope: Value = serde_json::from_str(data).map_err(|_| ProviderError::Invalid)?;
    let choice = &envelope["choices"][0];
    if choice["finish_reason"] == "content_filter" {
        return Err(ProviderError::Refused);
    }
    if choice["finish_reason"] != "stop" {
        return Err(ProviderError::Invalid);
    }
    choice["message"]["content"]
        .as_str()
        .map(str::to_owned)
        .ok_or(ProviderError::Invalid)
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let args: Vec<_> = std::env::args().collect();
    let port = args[1].parse().unwrap();
    let paths = [
        "/ok",
        "/wrong",
        "/hang",
        "/unavailable",
        "/rate",
        "/refused",
        "/denied",
        "/float",
        "/exponent",
        "/big-int",
        "/bool",
        "/string",
        "/duplicate",
        "/escaped-key",
        "/array",
        "/extra-key",
        "/at-byte-limit",
        "/over-byte-limit",
    ];
    let path = paths.iter().copied().find(|path| *path == args[2]).unwrap();
    let allowed = names(&["primary", "backup"]);
    let routes = [("primary", path), ("backup", "/ok")]
        .into_iter()
        .map(|(name, path)| Route {
            name: name.into(),
            contracts: names(&["proof.v1"]),
            call: Arc::new(move |_| {
                Box::pin(async move {
                    tokio::task::spawn_blocking(move || fixture_call(port, path))
                        .await
                        .map_err(|_| ProviderError::Unavailable)?
                })
            }),
            timeout: Duration::from_millis(250),
            capacity: 1,
        })
        .collect();
    let outcome = Router::new(routes, 64)
        .unwrap()
        .run(
            Request {
                prompt: "synthetic".into(),
                contract: "proof.v1",
                allowed: &allowed,
                budget: Duration::from_secs(2),
                max_attempts: 2,
            },
            |obj| obj.len() == 1 && obj.get("value").and_then(Value::as_i64) == Some(35),
        )
        .await;
    let name = |code| match code {
        Code::Accepted => "accepted",
        Code::TimedOut => "timeout",
        Code::Unavailable => "unavailable",
        Code::RateLimited => "rate_limit",
        Code::Invalid => "invalid",
        Code::Refused => "refused",
        Code::Denied => "denied",
        _ => "unexpected",
    };
    println!(
        "{}",
        serde_json::json!({
            "code": name(outcome.code),
            "attempts": outcome.attempts.iter().map(|a| name(a.code)).collect::<Vec<_>>(),
            "value": outcome.value,
        })
    );
}
