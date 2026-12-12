use anyhow::{ensure, Context, Result};
use latale_tools::spf::{ResId, SpfReader, SpfWriter};
use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};

fn main() -> Result<()> {
    let args: Vec<PathBuf> = env::args_os().skip(1).map(PathBuf::from).collect();
    ensure!(args.len() == 4, "usage: cvoice_overlay original.spf overlay paths.txt output.spf");
    let (original, overlay, manifest, output) = (&args[0], &args[1], &args[2], &args[3]);
    ensure!(!output.exists(), "output already exists");

    let reader = SpfReader::open(original)?;
    ensure!(reader.header().file_id == 13, "expected CVOICE FILE_ID 13");
    ensure!(reader.verify()?.is_empty(), "original CVOICE SPF failed integrity check");
    let mut replacements = BTreeMap::new();
    for name in fs::read_to_string(manifest)?.lines() {
        ensure!(name.starts_with("DATA/") && name.len() <= 127 && name.is_ascii()
                && name.split('/').all(|part| !part.is_empty() && part != "." && part != "..")
                && !name.contains(['\\', ':']), "invalid overlay path {name}");
        let previous = replacements.insert(name.to_owned(), fs::read(overlay.join(Path::new(name)))?);
        ensure!(previous.is_none(), "duplicate overlay path {name}");
    }
    ensure!(!replacements.is_empty(), "empty overlay");

    let mut writer = SpfWriter::new(13, reader.version(), "GBK");
    writer.set_encrypted(reader.is_encrypted());
    writer.set_desc(reader.header().desc_str());
    let source_entries = reader.file_infos();
    for (index, entry) in source_entries.iter().enumerate() {
        let name = entry.file_name_str_with_encoding(reader.encoding());
        ensure!(entry.res_id.0 == ResId::new(13, (index + 1) as u32).0,
                "cannot preserve non-sequential RESID for {name}");
        let normalized = name.replace('\\', "/").to_ascii_uppercase();
        let data = replacements.remove(&normalized)
            .unwrap_or_else(|| reader.get_file_data(entry).into_owned());
        writer.add_file(name, data);
    }
    for (name, data) in replacements {
        writer.add_file(name, data);
    }
    writer.write(output, None)?;
    let check = SpfReader::open(output).context("cannot read back output SPF")?;
    ensure!(check.verify()?.is_empty() && check.version() == reader.version()
            && check.is_encrypted() == reader.is_encrypted() && check.header().file_id == 13
            && check.header().desc == reader.header().desc && check.file_count() == writer.file_count(),
            "output SPF metadata or integrity check failed");
    let output_entries = check.file_infos();
    for (before, after) in source_entries.iter().zip(&output_entries) {
        ensure!(before.file_name_bytes() == after.file_name_bytes() && before.res_id.0 == after.res_id.0,
                "original CVOICE file name or RESID changed");
    }
    Ok(())
}
