use std::{fs, path::{Path, PathBuf}};
use serde::{Deserialize, Serialize};

pub const POINTER_FILE: &str = "storage-location.json";
pub const DATA_FOLDER: &str = "Douyin Analyst Data";

#[derive(Serialize, Deserialize)]
struct StorageLocation { data_dir: PathBuf }

pub fn resolve(default_dir: &Path) -> Result<PathBuf, String> {
    let pointer = default_dir.join(POINTER_FILE);
    if !pointer.exists() { return Ok(default_dir.to_path_buf()); }
    let value: StorageLocation = serde_json::from_slice(&fs::read(pointer).map_err(|e| e.to_string())?)
        .map_err(|_| "数据位置配置无法读取，请检查 storage-location.json".to_string())?;
    if !value.data_dir.is_absolute() || !value.data_dir.join("analyst.sqlite3").is_file() {
        return Err(format!("数据目录不可用：{}。请连接对应磁盘后重新打开软件。", value.data_dir.display()));
    }
    Ok(value.data_dir)
}

pub fn save(default_dir: &Path, destination: &Path) -> Result<(), String> {
    if !destination.is_absolute() || !destination.join("analyst.sqlite3").is_file() {
        return Err("新数据目录缺少已验证的数据库".into());
    }
    fs::create_dir_all(default_dir).map_err(|e| e.to_string())?;
    let temporary = default_dir.join(format!(".storage-location-{}.tmp", uuid::Uuid::new_v4()));
    let result = (|| {
        fs::write(&temporary, serde_json::to_vec(&StorageLocation { data_dir: destination.to_path_buf() })
            .map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
        fs::rename(&temporary, default_dir.join(POINTER_FILE)).map_err(|e| e.to_string())
    })();
    if temporary.exists() { let _ = fs::remove_file(temporary); }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_custom_and_missing_locations_preserve_the_saved_pointer() {
        let root = std::env::temp_dir().join(format!("douyin-storage-test-{}", uuid::Uuid::new_v4()));
        let default = root.join("default");
        let custom = root.join("中文 data");
        fs::create_dir_all(&custom).unwrap();
        assert_eq!(resolve(&default).unwrap(), default);
        assert!(save(&default, &custom).is_err());
        fs::write(custom.join("analyst.sqlite3"), b"fixture").unwrap();
        save(&default, &custom).unwrap();
        assert_eq!(resolve(&default).unwrap(), custom);
        let second = root.join("second");
        fs::create_dir(&second).unwrap();
        fs::write(second.join("analyst.sqlite3"), b"fixture").unwrap();
        save(&default, &second).unwrap();
        assert_eq!(resolve(&default).unwrap(), second);
        save(&default, &custom).unwrap();
        let saved = fs::read(default.join(POINTER_FILE)).unwrap();
        assert!(save(&default, &root.join("missing")).is_err());
        assert_eq!(fs::read(default.join(POINTER_FILE)).unwrap(), saved);
        fs::remove_file(custom.join("analyst.sqlite3")).unwrap();
        assert!(resolve(&default).is_err());
        // Only the unique test directory created above is removed.
        assert_eq!(root.parent(), Some(std::env::temp_dir().as_path()));
        fs::remove_dir_all(&root).unwrap();
    }
}
