use reqwest::blocking::{Client, Response};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs,io::{Read,Write},path::Path,sync::{Mutex,atomic::{AtomicBool,Ordering}},time::{Duration,Instant}};

const REPO:&str="Ghost652-star/ArchCode";
pub const VERSION:&str=env!("CARGO_PKG_VERSION");
static INFO: Mutex<Option<Value>>=Mutex::new(None);
static BUSY:AtomicBool=AtomicBool::new(false);
static STOP:AtomicBool=AtomicBool::new(false);
type Result<T>=std::result::Result<T,Box<dyn std::error::Error+Send+Sync>>;

fn client()->Result<Client>{
    Ok(Client::builder().https_only(true).user_agent("ArchCode-Desktop")
        .timeout(Duration::from_secs(180)).connect_timeout(Duration::from_secs(12))
        .redirect(reqwest::redirect::Policy::custom(|a|{
            if a.previous().len()<5 && a.url().scheme()=="https" &&
                matches!(a.url().host_str(),Some("release-assets.githubusercontent.com"|"objects.githubusercontent.com"|"github.com")){
                a.follow()
            } else {a.stop()}
        })).build()?)
}
fn fetch(client:&Client,url:&str)->Result<Response>{
    let r=client.get(url).send()?.error_for_status()?;
    if !r.status().is_success(){return Err("更新来源无效".into())}
    Ok(r)
}
pub fn info()->Value{INFO.lock().unwrap().clone().unwrap_or(json!({}))}
pub fn action(op:&str,root:&Path)->Result<Value>{
    if op=="status"{return Ok(info())}
    if op=="cancel"{STOP.store(true,Ordering::SeqCst);return Ok(info())}
    if BUSY.swap(true,Ordering::SeqCst){return Err("正在处理更新".into())}
    STOP.store(false,Ordering::SeqCst);
    let result=if op=="check"{check()}else{download(root)};
    BUSY.store(false,Ordering::SeqCst);
    if result.is_err(){if let Some(v)=INFO.lock().unwrap().as_mut(){v["phase"]=json!("idle");}}
    result
}
fn check()->Result<Value>{
    let url=format!("https://api.github.com/repos/{REPO}/releases/latest");
    let r=client()?.get(url).send()?;
    if r.status().as_u16()==404{return Err("没有公开发行版".into())}
    let data:Value=r.error_for_status()?.json()?;
    let tag=data["tag_name"].as_str().ok_or("无版本")?;
    let version=semver::Version::parse(tag.trim_start_matches('v'))?;
    if !version.pre.is_empty() || data["draft"]!=false || data["prerelease"]!=false{return Err("非正式版本".into())}
    let mut state=json!({"available":false});
    if version>semver::Version::parse(VERSION)?{
        let name=format!("ArchCode-{version}-windows-x64-setup.exe");
        let base=format!("https://github.com/{REPO}/releases/download/{tag}");
        let assets=data["assets"].as_array().ok_or("无附件")?;
        let size=assets.iter().find(|v|v["name"]==name && v["browser_download_url"]==format!("{base}/{name}"))
            .and_then(|v|v["size"].as_u64()).ok_or("没有安装包")?;
        if !(1..=512*1024*1024).contains(&size){return Err("大小异常".into())}
        state=json!({"available":true,"version":version.to_string(),"base":base,"name":name,"size":size,
            "notes":data["body"].as_str().unwrap_or("").chars().take(4000).collect::<String>(),"phase":"idle"});
    }
    *INFO.lock().unwrap()=Some(state.clone());
    Ok(state)
}
fn download(root:&Path)->Result<Value>{
    let mut s=info();
    let name=s["name"].as_str().ok_or("无新版")?.to_owned();
    let base=s["base"].as_str().unwrap().to_owned();
    let size=s["size"].as_u64().unwrap();
    let c=client()?;
    let mut sums=String::new();
    fetch(&c,&format!("{base}/SHA256SUMS.txt"))?.take(65536).read_to_string(&mut sums)?;
    let hash=sums.lines().find_map(|l|{
        let mut fields=l.split_whitespace();
        let h=fields.next()?;
        (fields.next()==Some(&name)).then(||h.to_ascii_lowercase())
    }).ok_or("无校验值")?;
    let dir=root.join("updates");
    fs::create_dir_all(&dir)?;
    let part=dir.join(format!("{name}.part"));
    let mut stream=fetch(&c,&format!("{base}/{name}"))?;
    let mut out=fs::File::create(&part)?;
    let mut sha=Sha256::new();
    let mut bytes=0u64;
    let started=Instant::now();
    let mut buf=[0u8;65536];
    loop{
        if STOP.load(Ordering::SeqCst){return Err("已取消".into())}
        let n=stream.read(&mut buf)?;
        if n==0{break}
        bytes+=n as u64;
        if bytes>size{return Err("大小异常".into())}
        out.write_all(&buf[..n])?;
        sha.update(&buf[..n]);
        s["phase"]=json!("downloading");
        s["bytes"]=json!(bytes);
        s["speed"]=json!(bytes as f64/started.elapsed().as_secs_f64().max(0.1));
        *INFO.lock().unwrap()=Some(s.clone());
    }
    drop(out);
    if bytes!=size || format!("{:x}",sha.finalize())!=hash{return Err("校验失败".into())}
    fs::rename(part,dir.join(name))?;
    s["phase"]=json!("ready");
    s["hash"]=json!(hash);
    *INFO.lock().unwrap()=Some(s.clone());
    Ok(s)
}
pub fn verified(root:&Path)->Result<std::path::PathBuf>{
    let s=info();
    if s["phase"]!="ready"{return Err("未就绪".into())}
    let file=root.join("updates").join(s["name"].as_str().unwrap());
    let mut h=Sha256::new();
    std::io::copy(&mut fs::File::open(&file)?,&mut h)?;
    if s["hash"]!=format!("{:x}",h.finalize()){return Err("文件已变化".into())}
    Ok(file)
}

#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn reject_changed_installer() {
        let root=std::env::temp_dir().join(format!("arch-verify-{}",std::process::id()));
        let dir=root.join("updates");
        fs::create_dir_all(&dir).unwrap();
        let file=dir.join("fake.exe");
        fs::write(&file,b"valid").unwrap();
        let hash=format!("{:x}",Sha256::digest(b"valid"));
        *INFO.lock().unwrap()=Some(json!({"phase":"ready","name":"fake.exe","hash":hash}));
        assert_eq!(verified(&root).unwrap(),file);
        fs::write(&file,b"tamper").unwrap();
        assert!(verified(&root).is_err());
        fs::remove_file(file).unwrap();
        fs::remove_dir(dir).unwrap();
        fs::remove_dir(root).unwrap();
    }
}
