#![windows_subsystem = "windows"]
use std::{fs, io::{BufRead, BufReader, Write}, os::windows::process::CommandExt, path::PathBuf, process::{Command, Stdio}};
use tauri::{Manager, WebviewWindowBuilder, WebviewUrl};
use winreg::{enums::HKEY_CURRENT_USER,RegKey};

mod update;
use serde_json::{json,Value};
use std::sync::{Mutex,atomic::{AtomicBool,Ordering}};
use tauri_plugin_notification::NotificationExt;
struct Desktop{data:PathBuf,origin:tauri::Url,close:Mutex<String>,busy:AtomicBool}
fn show(app:&tauri::AppHandle){
    if let Some(w)=app.get_webview_window("main"){let _=w.show();let _=w.unminimize();let _=w.set_focus();}
}
fn dispatch(w:&tauri::WebviewWindow,s:&str){
    let _=w.eval(format!("window.dispatchEvent(new CustomEvent('desktop-action',{{detail:'{s}'}}))"));
}
#[tauri::command]
async fn desktop(window:tauri::WebviewWindow, state:tauri::State<'_,Desktop>,op:String, value:String)->Result<Value,String>{
    if window.url().map_err(|_|"无效窗口")?.origin()!=state.origin.origin(){return Err("无效来源".into())}
    let data=state.data.clone();
    match op.as_str(){
        "version"=>return Ok(json!(update::VERSION)),
        "min"=>window.minimize().ok(),
        "max"=>if window.is_maximized().unwrap_or(false){window.unmaximize().ok()}else{window.maximize().ok()},
        "drag"=>window.start_dragging().ok(),
        "hide"=>window.hide().ok(),
        "close"=>window.close().ok(),
        "prefs"=>{*state.close.lock().unwrap()=value;Some(())},
        "busy"=>{state.busy.store(value=="1",Ordering::SeqCst);Some(())},
        "quit"=>{window.app_handle().exit(0);Some(())},
        "restart"=>{window.app_handle().request_restart();Some(())},
        "notify"=>if !window.is_focused().unwrap_or(true){
            window.app_handle().notification().builder().title("ArchCode").body(value).show().ok()
        }else{Some(())},
        "install"=>{
            if state.busy.load(Ordering::SeqCst){return Err("请先等待任务完成".into())}
            let file=update::verified(&data).map_err(|_|"请重新下载更新")?;
            Command::new(file).spawn().map_err(|_|"安装程序启动失败")?;
            window.app_handle().exit(0);
            Some(())
        },
        "status"|"check"|"download"|"cancel"=>{
            return tauri::async_runtime::spawn_blocking(move ||update::action(&op,&data).map_err(|e|{
                if e.is::<reqwest::Error>(){"访问 GitHub 失败，请检查网络".into()}else{e.to_string()}
            })).await.map_err(|_|"更新任务失败")?;
        },
        _=>None
    }.ok_or("操作未完成")?;
    Ok(Value::Null)
}

fn main() {
    let result = tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![desktop])
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(w) = app.get_webview_window("main") {
                let _=w.show();let _ = w.unminimize();
                let _ = w.set_focus();
            }
        }))
        .setup(|app| {
            let root = std::env::current_exe()?.parent().unwrap().to_owned();
            let data = PathBuf::from(RegKey::predef(HKEY_CURRENT_USER)
                .open_subkey(r"Software\ArchCode")?.get_value::<String,_>("DataDirectory")?).canonicalize()?;
            let real_root=root.canonicalize()?;
            if data.starts_with(&real_root) || real_root.starts_with(&data) {
                return Err("Invalid data directory".into());
            }
            let data=match data.to_str().and_then(|s|s.strip_prefix(r"\\?\")){
                Some(s) if s.as_bytes().get(1)==Some(&b':') => PathBuf::from(s),
                _=>data
            };
            let paths:Value=serde_json::from_slice(&fs::read(data.join("storage.json")).unwrap_or_default()).unwrap_or_default();
            let logs=paths["logs"].as_str().map(PathBuf::from).unwrap_or_else(||data.join("logs"));
            let cache=paths["cache"].as_str().map(PathBuf::from).unwrap_or_else(||data.join("webview"));
            fs::create_dir_all(&logs)?;
            let path = logs.join("backend.log");
            if path.metadata().map(|m|m.len()).unwrap_or(0)>2_000_000 {
                fs::rename(&path, logs.join("backend.log.1"))?;
            }
            let log = fs::OpenOptions::new().create(true).append(true).open(path)?;
            let mut child = Command::new(root.join("backend/backend.exe"))
                .current_dir(&data).env("ARCHCODE_RUNTIME","desktop")
                .env("ARCHCODE_DATA_DIR",&data)
                .creation_flags(0x08000000)
                .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(log).spawn()?;
            let mut line = String::new();
            let mut reader=BufReader::new(child.stdout.take().unwrap());
            let (tx,rx)=std::sync::mpsc::channel();
            std::thread::spawn(move||{
                if reader.read_line(&mut line).is_ok(){let _=tx.send((line,reader));}
            });
            let Ok((line,reader))=rx.recv_timeout(std::time::Duration::from_secs(45)) else{
                let _=child.kill();
                return Err("Backend startup failed".into())
            };
            let url: tauri::Url = line.trim().parse()?;
            if url.host_str()!=Some("127.0.0.1") { return Err("Invalid backend".into()); }
            let origin = url.origin();

            let permission=json!({"identifier":"loopback-main","local":false,"windows":["main"],
                "remote":{"urls":[format!("{}/*",origin.ascii_serialization())]},"permissions":["allow-desktop"]});
            app.add_capability(permission.to_string().as_str())?;
            app.manage(Desktop{data:data.clone(),origin:url.clone(),close:Mutex::new("exit".into()),busy:AtomicBool::new(false)});
            let window=WebviewWindowBuilder::new(app,"main",WebviewUrl::External(url)).disable_drag_drop_handler()
                .title("ArchCode").inner_size(1320.,850.).min_inner_size(800.,550.)
                .decorations(false).data_directory(cache)
                .on_navigation(move |u| u.origin()==origin)
                .build()?;
            let bounds=data.join("window.json");
            if let Ok(bytes)=fs::read(&bounds){
                if let Ok((x,y,w,h,max))=serde_json::from_slice::<(i32,i32,u32,u32,bool)>(&bytes){
                    if let Ok(Some(m))=window.monitor_from_point((x+40) as f64,(y+20) as f64){
                        let _=window.set_size(tauri::PhysicalSize::new(w.min(m.size().width),h.min(m.size().height)));
                        let _=window.set_position(tauri::PhysicalPosition::new(x,y));
                    }
                    if max{let _=window.maximize();}
                }
            }
            let w=window.clone();
            window.on_window_event(move|event|{
                let st=w.state::<Desktop>();
                if let tauri::WindowEvent::CloseRequested{api,..}=event{
                    api.prevent_close();
                    let mode=st.close.lock().unwrap().clone();
                    if mode=="tray"{let _=w.hide();}
                    else if mode=="ask" || st.busy.load(Ordering::SeqCst){dispatch(&w,"close")}
                    else{w.app_handle().exit(0)}
                }
                if matches!(event,tauri::WindowEvent::Moved(_)|tauri::WindowEvent::Resized(_)) && !w.is_minimized().unwrap_or(true){
                    if let (Ok(pos),Ok(sz))=(w.outer_position(),w.inner_size()){
                        let _=fs::write(&bounds,json!([pos.x,pos.y,sz.width,sz.height,w.is_maximized().unwrap_or(false)]).to_string());
                    }
                }
            });
            let menu=tauri::menu::MenuBuilder::new(app).text("show","显示工作台").text("new","新建对话")
                .text("pick","打开工作区").separator().text("settings","设置").text("updates","检查更新").separator().text("quit","退出 ArchCode").build()?;
            tauri::tray::TrayIconBuilder::new().icon(app.default_window_icon().unwrap().clone()).menu(&menu)
                .on_menu_event(|app,event|{
                    show(app);
                    if let Some(w)=app.get_webview_window("main"){dispatch(&w,event.id().as_ref())}
                }).build(app)?;
            use tauri_plugin_dialog::DialogExt;
            let handle=app.handle().clone();
            std::thread::spawn(move || {
                for request in reader.lines().map_while(Result::ok) {
                    if request != "PICK" { continue; }
                    let Some(window)=handle.get_webview_window("main") else {break};
                    let picked=handle.dialog().file().set_parent(&window).blocking_pick_folder();
                    let path=picked.map(|p|p.to_string());
                    if writeln!(child.stdin.as_mut().unwrap(),"{}",serde_json::to_string(&path).unwrap()).is_err(){break;}
                }
                let _=child.wait();
                if let Some(w)=handle.get_webview_window("main"){dispatch(&w,"lost");}
            });
            Ok(())
        }).run(tauri::generate_context!());
    if result.is_err() {
        let _ = Command::new("msg.exe").args(["*", "ArchCode 启动失败，请检查数据目录与 backend.log"]).creation_flags(0x08000000).status();
    }
}
