//! A separate MCP client for FLStudioMCP. Never run this on an audio thread.
use rmcp::{ServiceExt, model::CallToolRequestParams, object, transport::TokioChildProcess};
use std::{error::Error, ffi::OsString, path::PathBuf, time::Duration};
use tokio::process::Command;

#[derive(Debug, PartialEq)]
enum Action {
    List,
    Status,
    TuneStatus,
    Analyze(PathBuf),
    WrapperAnalysis(u32),
    Capture(f64),
    Play,
    Stop,
}

fn parse_action(args: &[OsString]) -> Result<Action, &'static str> {
    match args {
        [a] if a == "list" => Ok(Action::List),
        [a] if a == "status" => Ok(Action::Status),
        [a] if a == "tune-status" => Ok(Action::TuneStatus),
        [a] if a == "play" => Ok(Action::Play),
        [a] if a == "stop" => Ok(Action::Stop),
        [a, path] if a == "analyze" => Ok(Action::Analyze(PathBuf::from(path))),
        [a, pid] if a == "wrapper-analysis" => pid
            .to_str()
            .and_then(|s| s.parse::<u32>().ok())
            .filter(|pid| *pid > 0)
            .map(Action::WrapperAnalysis)
            .ok_or("wrapper-analysis requires a positive process ID"),
        [a, seconds] if a == "capture" => seconds
            .to_str()
            .and_then(|s| s.parse::<f64>().ok())
            .filter(|s| (0.5..=60.0).contains(s))
            .map(Action::Capture)
            .ok_or("capture duration must be between 0.5 and 60 seconds"),
        _ => Err(
            "expected list, status, tune-status, analyze <wav>, wrapper-analysis <pid>, capture <seconds>, play, or stop",
        ),
    }
}

fn wav_path(path: PathBuf) -> Result<String, Box<dyn Error>> {
    if !path.is_absolute() {
        return Err("WAV path must be absolute".into());
    }
    let path = path.canonicalize()?;
    let metadata = path.metadata()?;
    if !metadata.is_file()
        || metadata.len() > 256 * 1024 * 1024
        || !path
            .extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("wav"))
    {
        return Err("expected a WAV file of at most 256 MiB".into());
    }
    Ok(path.to_str().ok_or("WAV path is not UTF-8")?.to_owned())
}

async fn run() -> Result<(), Box<dyn Error>> {
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    let separator = args
        .iter()
        .position(|a| a == "--")
        .ok_or("usage: fl-agent-client [--allow-transport] [--allow-capture] <action> -- <server.exe> [args...]")?;
    let mut start = 0;
    let mut allow_transport = false;
    let mut allow_capture = false;
    while start < separator {
        if args[start] == "--allow-transport" {
            allow_transport = true;
        } else if args[start] == "--allow-capture" {
            allow_capture = true;
        } else {
            break;
        }
        start += 1;
    }
    let action_args = &args[start..separator];
    let action = parse_action(action_args)?;
    if matches!(action, Action::Play | Action::Stop) && !allow_transport {
        return Err("transport changes require --allow-transport".into());
    }
    if matches!(action, Action::Capture(_)) && !allow_capture {
        return Err("live audio capture requires --allow-capture".into());
    }
    let wav = match &action {
        Action::Analyze(path) => Some(wav_path(path.clone())?),
        _ => None,
    };
    let server = args
        .get(separator + 1)
        .ok_or("missing MCP server executable")?;
    let mut command = Command::new(server);
    command.args(&args[separator + 2..]);
    command.kill_on_drop(true);
    // FLStudioMCP 2.0 defaults to compact routers. Request the typed tools
    // used by this client in the child process only.
    command.env("FLMCP_TOOLSETS", "compact,audio,transport");
    #[cfg(windows)]
    command.creation_flags(0x08000000);
    let client = ().serve(TokioChildProcess::new(command)?).await?;
    let result = match action {
        Action::List => {
            let tools = client.list_all_tools().await?;
            serde_json::json!({"tools": tools.iter().map(|t| t.name.as_ref()).collect::<Vec<&str>>()})
        }
        other => {
            let (name, arguments) = match other {
                Action::Status => ("transport_status", object!({})),
                Action::TuneStatus => ("fl_status", object!({})),
                Action::Analyze(_) => (
                    "audio_analyze",
                    object!({"path": wav, "extract_melody": false}),
                ),
                Action::WrapperAnalysis(pid) => ("read_wrapper_analysis", object!({"pid": pid})),
                Action::Capture(seconds) => (
                    "audio_capture_live",
                    object!({"seconds": seconds, "backend": "wasapi_process",
                        "strict_fl_only": true, "analyze": true, "include_media": false}),
                ),
                Action::Play => ("transport_play", object!({})),
                Action::Stop => ("transport_stop", object!({})),
                Action::List => unreachable!(),
            };
            serde_json::to_value(
                client
                    .call_tool(CallToolRequestParams::new(name).with_arguments(arguments))
                    .await?,
            )?
        }
    };
    println!("{}", serde_json::to_string_pretty(&result)?);
    client.cancel().await?;
    if result.get("isError").and_then(|v| v.as_bool()) == Some(true)
        || result
            .get("structuredContent")
            .and_then(|v| v.get("ok"))
            .and_then(|v| v.as_bool())
            == Some(false)
        || result
            .get("content")
            .and_then(|v| v.as_array())
            .is_some_and(|items| {
                items.iter().any(|item| {
                    item.get("text")
                        .and_then(|v| v.as_str())
                        .and_then(|s| serde_json::from_str::<serde_json::Value>(s).ok())
                        .and_then(|v| v.get("ok").and_then(|v| v.as_bool()))
                        == Some(false)
                })
            })
    {
        return Err("MCP tool reported an error".into());
    }
    Ok(())
}

#[tokio::main]
async fn main() {
    match tokio::time::timeout(Duration::from_secs(180), run()).await {
        Ok(Ok(())) => {}
        Ok(Err(error)) => {
            eprintln!("{error}");
            std::process::exit(1);
        }
        Err(_) => {
            eprintln!("MCP request timed out; a transport action may already have occurred");
            std::process::exit(1);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(values: &[&str]) -> Vec<OsString> {
        values.iter().map(OsString::from).collect()
    }

    #[test]
    fn actions_are_explicit() {
        assert_eq!(parse_action(&args(&["status"])), Ok(Action::Status));
        assert_eq!(
            parse_action(&args(&["analyze", "sample.wav"])),
            Ok(Action::Analyze("sample.wav".into()))
        );
        assert!(parse_action(&args(&["call", "arbitrary"])).is_err());
        assert_eq!(
            parse_action(&args(&["wrapper-analysis", "123"])),
            Ok(Action::WrapperAnalysis(123))
        );
        assert!(parse_action(&args(&["wrapper-analysis", "0"])).is_err());
        assert!(parse_action(&args(&["wrapper-analysis", "invalid"])).is_err());
        assert!(parse_action(&args(&["play", "extra"])).is_err());
        assert_eq!(
            parse_action(&args(&["capture", "4"])),
            Ok(Action::Capture(4.0))
        );
        assert!(parse_action(&args(&["capture", "NaN"])).is_err());
        assert!(parse_action(&args(&["capture", "61"])).is_err());
    }

    #[test]
    fn relative_audio_paths_are_rejected() {
        assert!(wav_path("sample.wav".into()).is_err());
    }
}
