use blind_bigint::Nat;
use blind_codec::Limits;
use blind_core::{Pool, PoolConfig};
use blind_store::{DeltaSaveStats, DiskStore, StoreError, SyncMode};
use clap::{Args, ValueEnum};
use std::collections::{HashSet, VecDeque};
use std::fs::File;
use std::io::{self, BufRead, BufReader, BufWriter, Cursor, Write};
use std::path::{Path, PathBuf};
use std::time::Instant;

pub const WAL_WINDOW_PIDS: usize = 64;
const WAL_CHECKPOINT_BYTES: u64 = 4 * 1024 * 1024;
const WAL_CHECKPOINT_BACKOFF: usize = 16;
const STDOUT_FLUSH_LINES: usize = 32;

#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum, Default)]
pub enum ReplSyncMode {
    #[default]
    Normal,
    Full,
}

#[derive(Debug, Clone, Args)]
pub struct ReplArgs {
    #[arg(long)]
    pub db: Option<PathBuf>,
    #[arg(long, default_value_t = 256)]
    pub max_ram_mb: usize,
    #[arg(long)]
    pub l0: bool,
    #[arg(long)]
    pub d0: bool,
    #[arg(long, value_name = "FILE|-")]
    pub batch: Option<PathBuf>,
    #[arg(long)]
    pub preload_first: bool,
    #[arg(long, value_enum, default_value_t = ReplSyncMode::Normal)]
    pub sync: ReplSyncMode,
}

/// Bounded 64-PID WAL flush tracker with >= 4 MiB checkpoint truncation and +16 retry backoff.
#[derive(Default)]
pub struct WindowFlushTracker {
    wal_path: PathBuf,
    window: VecDeque<(Nat, Limits)>,
    pending: usize,
    cooldown: usize,
    pub stats: DeltaSaveStats,
    pub checkpoints: u64,
    pub flush_ms: f64,
}

impl WindowFlushTracker {
    pub fn new(db_path: &Path) -> Self {
        let wal_path = PathBuf::from(format!("{}-wal", db_path.display()));
        Self {
            wal_path,
            window: VecDeque::with_capacity(WAL_WINDOW_PIDS),
            ..Self::default()
        }
    }
    pub fn record_pid(&mut self, pid: Nat, lim: Limits) {
        if self.window.len() >= WAL_WINDOW_PIDS {
            self.window.pop_front();
        }
        self.window.push_back((pid, lim));
        self.pending += 1;
    }
    pub fn flush(
        &mut self,
        st: &mut DiskStore,
        pool: &mut Pool,
    ) -> Result<DeltaSaveStats, StoreError> {
        let t0 = Instant::now();
        let d = st.save_pool_delta_stats(pool)?;
        self.pending = 0;
        self.stats.total_rows += d.total_rows;
        self.stats.d0_entry_rows += d.d0_entry_rows;
        self.stats.written_bytes += d.written_bytes;
        self.check_checkpoint(st, WAL_CHECKPOINT_BYTES);
        self.flush_ms += t0.elapsed().as_secs_f64() * 1000.0;
        Ok(d)
    }
    fn check_checkpoint(&mut self, store: &DiskStore, threshold: u64) {
        if self.cooldown > 0 {
            self.cooldown -= 1;
            return;
        }
        if std::fs::metadata(&self.wal_path).map_or(0, |m| m.len()) >= threshold {
            self.cooldown = match store.checkpoint_truncate() {
                Ok(()) => {
                    self.checkpoints += 1;
                    0
                }
                Err(_) => WAL_CHECKPOINT_BACKOFF,
            };
        }
    }
}

struct BufOut<W: Write>(BufWriter<W>, usize);
impl<W: Write> BufOut<W> {
    fn line(&mut self, s: &str) -> io::Result<()> {
        writeln!(self.0, "{s}")?;
        self.1 += 1;
        if self.1 >= STDOUT_FLUSH_LINES {
            self.1 = 0;
            self.0.flush()?;
        }
        Ok(())
    }
    fn prompt(&mut self, s: &str) -> io::Result<()> {
        write!(self.0, "{s}")?;
        self.1 = 0;
        self.0.flush()
    }
}

type ParsedVec = (Vec<Nat>, Vec<bool>, Option<(usize, u64, u64)>);

fn parse_vec(line: &str, width: usize) -> Option<ParsedVec> {
    let toks: Vec<&str> = line.split_whitespace().collect();
    if toks.len() > width {
        return None;
    }
    let (mut base, mut hi_f, mut rng) = (vec![Nat::ZERO; width], vec![false; width], None);
    for (i, tok) in toks.iter().enumerate() {
        let mut s = *tok;
        if s.len() >= 3 && s.starts_with('(') && s.ends_with(')') {
            hi_f[i] = true;
            s = &s[1..s.len() - 1];
        }
        if let Some((a, b)) = s.split_once('-') {
            if rng.is_some() {
                return None;
            }
            let (lo, hi) = (a.parse::<u64>().ok()?, b.parse::<u64>().ok()?);
            if lo > hi {
                return None;
            }
            rng = Some((i, lo, hi));
        } else {
            base[i] = Nat::from_decimal_str(s).ok()?;
        }
    }
    Some((base, hi_f, rng))
}

fn fmt_vals(vals: &[Nat], hi: &[bool]) -> String {
    let f = |(i, v): (usize, &Nat)| {
        let d = v.to_decimal_string();
        if hi.get(i).copied().unwrap_or(false) {
            format!("({d})")
        } else {
            d
        }
    };
    vals.iter().enumerate().map(f).collect::<Vec<_>>().join(" ")
}

fn batch_pids(lines: &[String], lim: Limits, cap: usize) -> Vec<(Nat, Limits)> {
    let (mut out, mut seen, mut in_body) = (Vec::new(), HashSet::new(), false);
    for raw in lines {
        let s = raw.trim();
        if s.is_empty() || s == "0" {
            in_body = false;
            continue;
        }
        if !in_body {
            if let Ok(pid) = Nat::from_decimal_str(s) {
                if !pid.is_zero() {
                    in_body = true;
                    if seen.insert(pid.clone()) {
                        out.push((pid, lim));
                        if out.len() >= cap {
                            break;
                        }
                    }
                }
            }
        }
    }
    out
}

pub fn run_repl(args: ReplArgs) -> Result<(), Box<dyn std::error::Error>> {
    let Some(ref p) = args.batch else {
        return run_repl_io(&args, io::stdin().lock(), io::stdout().lock(), None);
    };
    let lines: Vec<String> = if p == Path::new("-") {
        io::stdin().lock().lines().collect::<Result<_, _>>()?
    } else {
        BufReader::new(File::open(p)?)
            .lines()
            .collect::<Result<_, _>>()?
    };
    run_repl_io(
        &args,
        BufReader::new(Cursor::new(lines.join("\n"))),
        io::stdout().lock(),
        Some(&lines),
    )
}

fn flush_opt(
    st: &mut Option<DiskStore>,
    tr: &mut Option<WindowFlushTracker>,
    pool: &mut Pool,
    force: bool,
) -> (usize, f64) {
    let (Some(s), Some(t)) = (st.as_mut(), tr.as_mut()) else {
        return (0, 0.0);
    };
    if !force && t.pending < WAL_WINDOW_PIDS {
        return (0, 0.0);
    }
    let t0 = Instant::now();
    let wb = t.flush(s, pool).map_or(0, |d| d.written_bytes);
    (wb, t0.elapsed().as_secs_f64() * 1000.0)
}

fn pct(xs: &[f64], p: f64) -> f64 {
    if xs.is_empty() {
        0.0
    } else {
        xs[((xs.len() as f64 * p) as usize).min(xs.len() - 1)]
    }
}

fn run_repl_io<R: BufRead, W: Write>(
    args: &ReplArgs,
    reader: R,
    writer: W,
    batch: Option<&[String]>,
) -> Result<(), Box<dyn std::error::Error>> {
    let (total_t0, is_batch) = (Instant::now(), batch.is_some());
    let lim = Limits {
        max_depth: args.l0.then_some(0),
        max_deltas: args.d0.then_some(0),
        ..Limits::default()
    };
    let mut pool = Pool::new(PoolConfig {
        max_ram_bytes: args.max_ram_mb * 1024 * 1024,
        ..PoolConfig::default()
    });
    let sync = if args.sync == ReplSyncMode::Full {
        SyncMode::Full
    } else {
        SyncMode::Normal
    };
    let mut store = args
        .db
        .as_ref()
        .map(|p| DiskStore::open_with_sync(p, sync))
        .transpose()?;
    let mut tracker = args.db.as_deref().map(WindowFlushTracker::new);
    let (mut loaded, mut preload_ms) = (0usize, 0.0);
    if args.preload_first {
        if let (Some(st), Some(bl)) = (&store, batch) {
            let reqs = batch_pids(bl, lim, WAL_WINDOW_PIDS);
            if !reqs.is_empty() {
                let t0 = Instant::now();
                loaded += st.load_selected(&mut pool, &reqs)?.matched_pids;
                preload_ms = t0.elapsed().as_secs_f64() * 1000.0;
            }
        }
    }

    let (sess_t0, mut lines, mut out) = (
        Instant::now(),
        reader.lines(),
        BufOut(BufWriter::new(writer), 0),
    );
    let (mut pids, mut evals, mut sel_ms, mut eval_ms) = (0usize, 0usize, Vec::new(), Vec::new());
    'outer: loop {
        if !is_batch {
            out.prompt("0> ")?;
        }
        let Some(Ok(raw)) = lines.next() else { break };
        let line = raw.trim();
        if line.is_empty() || line == "0" {
            break;
        }
        let Ok(pid) = Nat::from_decimal_str(line) else {
            continue;
        };
        if pid.is_zero() {
            break;
        }

        let (before, t0) = (pool.stats().tracked_bytes, Instant::now());
        let key = (pid.clone(), lim);
        if !pool
            .pid_index()
            .get(&key)
            .is_some_and(|h| pool.get_ir(h).is_some())
        {
            if let Some(st) = &store {
                loaded += st.load_selected(&mut pool, &[key])?.matched_pids;
            }
        }
        let Ok(ir) = pool.analyze(&pid, &lim, None) else {
            continue;
        };
        let ms = t0.elapsed().as_secs_f64() * 1000.0;
        sel_ms.push(ms);
        pids += 1;
        if let Some(tr) = &mut tracker {
            tr.record_pid(pid, lim);
        }
        out.line(&format!(
            "{:.4} KB, {ms:.4} ms",
            pool.stats().tracked_bytes.saturating_sub(before) as f64 / 1000.0
        ))?;

        let (mut sv, mut steps) = (None::<usize>, Nat::ONE);
        loop {
            if !is_batch {
                out.prompt(&format!("{}> ", ir.width))?;
            }
            let Some(Ok(in_raw)) = lines.next() else {
                let _ = flush_opt(&mut store, &mut tracker, &mut pool, true);
                break 'outer;
            };
            let s = in_raw.trim();
            if s.is_empty() || s == "0" {
                let (wb, ms) = flush_opt(&mut store, &mut tracker, &mut pool, !is_batch);
                out.line(&format!("{:.4} KB, {ms:.4} ms", wb as f64 / 1000.0))?;
                break;
            }
            if let Some(r) = s.strip_prefix(":stop ") {
                sv = (r.trim() != "off").then(|| r.trim().parse().ok()).flatten();
            } else if let Some(r) = s.strip_prefix(":steps ") {
                if let Ok(n) = Nat::from_decimal_str(r.trim()) {
                    steps = n;
                }
            } else if let Some((base, hi_f, range)) = parse_vec(s, ir.width) {
                let (eb, et0) = (pool.stats().tracked_bytes, Instant::now());
                let mut eval1 = |v: &[Nat]| -> io::Result<()> {
                    if !v.iter().all(Nat::is_zero) {
                        if let Ok(res) = pool.evaluate(&ir, v, &steps, sv) {
                            out.line(&fmt_vals(&res.values, &hi_f))?;
                            evals += 1;
                        }
                    }
                    Ok(())
                };
                if let Some((idx, lo, hi)) = range {
                    for rv in lo..=hi {
                        let mut v = base.clone();
                        v[idx] = Nat::from_u64(rv);
                        eval1(&v)?;
                    }
                } else {
                    eval1(&base)?;
                }
                let ems = et0.elapsed().as_secs_f64() * 1000.0;
                eval_ms.push(ems);
                out.line(&format!(
                    "{:.4} KB, {ems:.4} ms",
                    pool.stats().tracked_bytes.saturating_sub(eb) as f64 / 1000.0
                ))?;
            }
        }
    }

    if pool.has_dirty() {
        let _ = flush_opt(&mut store, &mut tracker, &mut pool, true);
    }
    if is_batch {
        let (s_ms, t_ms) = (
            sess_t0.elapsed().as_secs_f64() * 1000.0,
            total_t0.elapsed().as_secs_f64() * 1000.0,
        );
        sel_ms.sort_by(f64::total_cmp);
        eval_ms.sort_by(f64::total_cmp);
        let ps = pool.stats();
        let (ds, ck, fm) = tracker
            .as_ref()
            .map_or((DeltaSaveStats::default(), 0, 0.0), |t| {
                (t.stats, t.checkpoints, t.flush_ms)
            });
        out.line(&format!(
            "summary: {{\"pids\":{pids},\"evals\":{evals},\"loaded_pids\":{loaded},\"ir_hits\":{},\"ir_misses\":{},\"preload_ms\":{preload_ms:.4},\"select_p50_ms\":{:.4},\"select_p95_ms\":{:.4},\"eval_p50_ms\":{:.4},\"eval_p95_ms\":{:.4},\"written_rows\":{},\"d0_entry_rows\":{},\"written_bytes\":{},\"checkpoints\":{ck},\"flush_ms\":{fm:.4},\"session_ms\":{s_ms:.4},\"total_ms\":{t_ms:.4}}}",
            ps.ir_hits, ps.ir_misses, pct(&sel_ms, 0.5), pct(&sel_ms, 0.95), pct(&eval_ms, 0.5), pct(&eval_ms, 0.95), ds.total_rows, ds.d0_entry_rows, ds.written_bytes,
        ))?;
    }
    out.1 = 0;
    out.0.flush()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use blind_codec::{encode, Node, Row};
    use std::time::{SystemTime, UNIX_EPOCH};

    fn run_b(a: &ReplArgs, s: &str) -> String {
        let ls: Vec<String> = s.lines().map(str::to_string).collect();
        let mut out = Vec::new();
        run_repl_io(a, BufReader::new(Cursor::new(s)), &mut out, Some(&ls)).unwrap();
        String::from_utf8(out).unwrap()
    }
    fn stat(out: &str, k: &str) -> usize {
        let l = out.lines().find(|l| l.starts_with("summary: ")).unwrap();
        let r = &l[l.find(&format!("\"{k}\":")).unwrap() + k.len() + 3..];
        r[..r.find([',', '}']).unwrap()].parse().unwrap()
    }

    #[test]
    fn batch_lazy_select_hot_repeat_orbit_and_window_checkpoint() {
        let ns = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir();
        let (db, bf) = (
            dir.join(format!("r_{ns}.sqlite")),
            dir.join(format!("r_{ns}.txt")),
        );
        let r = |s, t| Node::Ordinary(Row::new(vec![s], vec![], vec![t]));
        let mut lim = Limits::l0();
        lim.max_deltas = Some(0);
        let pid = encode(&[r(0, 1), r(1, 2), r(2, 3)], &lim).unwrap().0;
        let p = pid.to_decimal_string();
        let (s1, s3) = (
            format!("{p}\n:stop 0\n1 0 0 0\n0\n0\n"),
            format!("{p}\n:stop 0\n1 0 0 1\n0\n0\n"),
        );
        let mut a = ReplArgs {
            db: Some(db.clone()),
            max_ram_mb: 64,
            l0: true,
            d0: true,
            batch: Some(PathBuf::from("-")),
            preload_first: false,
            sync: ReplSyncMode::Full,
        };
        assert!(stat(&run_b(&a, &s1), "written_bytes") > 0);
        let st_full = DiskStore::open_with_sync(&db, SyncMode::Full).unwrap();
        assert_eq!(st_full.sync_mode().unwrap(), SyncMode::Full);
        drop(st_full);

        (a.preload_first, a.sync) = (true, ReplSyncMode::Normal);
        let o2 = run_b(&a, &s1);
        assert_eq!((stat(&o2, "loaded_pids"), stat(&o2, "ir_misses")), (1, 0));
        assert_eq!(stat(&o2, "written_bytes"), 0);
        let o3 = run_b(&a, &s3);
        let wb3 = stat(&o3, "written_bytes");
        let d3 = stat(&o3, "d0_entry_rows");
        assert_eq!(stat(&o3, "ir_misses"), 0);
        assert!(
            d3 == 1 || d3 == 2,
            "expected 1 orbit + optional fz row, got {d3}"
        );
        assert!(
            wb3 > 0 && wb3 <= 64,
            "expected compact v5 orbit delta, got {wb3}"
        );
        assert_eq!(stat(&run_b(&a, &s3), "written_bytes"), 0);

        let sc: String = (1u64..=70).map(|x| format!("{x}\n1 0\n0\n")).collect();
        std::fs::write(&bf, format!("{sc}0\n")).unwrap();
        (a.batch, a.preload_first) = (Some(bf.clone()), false);
        run_repl(a.clone()).unwrap();
        let _ = std::fs::remove_file(&bf);

        let store = DiskStore::open(&db).unwrap();
        let mut tr = WindowFlushTracker::new(&db);
        let wal_len = std::fs::metadata(&tr.wal_path).map_or(0, |m| m.len());
        if wal_len < 32 {
            std::fs::write(&tr.wal_path, vec![0u8; 64]).unwrap();
        }
        tr.check_checkpoint(&store, 32);
        assert_eq!(tr.checkpoints, 1);
        drop(store);

        let mut iout = Vec::new();
        (a.l0, a.d0, a.batch) = (false, false, None);
        let cur = BufReader::new(Cursor::new("7\n(1-2) 3\n0\n0\n"));
        run_repl_io(&a, cur, &mut iout, None).unwrap();
        let txt = String::from_utf8(iout).unwrap();
        assert!(txt.contains("0> ") && txt.contains("2> ") && txt.contains("(0) 4\n(0) 5\n"));
        let d = db.to_string_lossy();
        for ext in ["", "-wal", "-shm"] {
            let _ = std::fs::remove_file(format!("{d}{ext}"));
        }
    }
}
