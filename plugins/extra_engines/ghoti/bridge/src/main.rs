//! ghoti (https://github.com/morioprog/ghoti, MIT License) を Universal Engine Dock のぷよの規格で動かすブリッジ。
//!
//! 規格は docs/ENGINE_SPEC.md の「4. ぷよの規格」。ここでは入出力の変換だけを行い、手の選び方は ghoti のまま。
//! ghoti は時間をフレーム数で、UED は「連鎖が終わるまでに置ける手数」で扱うので、1手 = 60 フレームとして換算する。
//! ghoti はおじゃま1個 = 70点で固定(時間とともに減る分は知らない)。
//!
//! 起動引数: --think-frame N  考える量(配布元の切り替えのまま。0〜2 = 軽い、3〜8 = 中、9以上 = 重い。既定 0)

use std::io::{BufRead, Write};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::time::Instant;

use cpu::bot::{BeamSearchAI, PlayerState, AI};
use puyoai::{
    color::{Color, PuyoColor},
    column_puyo_list::ColumnPuyoList,
    decision::Decision,
    es_field::EsCoreField,
    field::CoreField,
    kumipuyo::Kumipuyo,
    plan::Plan,
    rensa_detector::{detector::detect_by_drop, PurposeForFindingRensa},
};
use serde_json::{json, Value};

const DEFAULT_TARGET_POINT: i64 = 70; // おじゃま1個に必要な点
const FRAMES_PER_MOVE: usize = 60; // 1手にかかるフレーム数(UED の見積もりの1手 = 1秒に合わせる)
const ALL_CLEAR_SCORE: usize = 30 * 70; // 全消しのボーナスを点に直したもの
const MAIN_CHAIN_COUNT: usize = 4; // これ以上の連鎖を本線発火と表示する(ama のブリッジと同じ)
const DIRECTIONS: [&str; 4] = ["UP", "RIGHT", "DOWN", "LEFT"];

type Res<T> = Result<T, String>;

// ---- 入力の解釈 ----

fn color(c: char) -> Res<PuyoColor> {
    Ok(match c {
        '.' => PuyoColor::EMPTY,
        '#' => PuyoColor::OJAMA, // ghoti の文字では # は壁なので、from_byte には渡さない
        'R' | 'Y' | 'G' | 'B' => PuyoColor::from_byte(c as u8),
        _ => return Err(format!("unknown cell: {c}")),
    })
}

fn letter(c: PuyoColor) -> char {
    match c {
        PuyoColor::RED => 'R',
        PuyoColor::YELLOW => 'Y',
        PuyoColor::GREEN => 'G',
        PuyoColor::BLUE => 'B',
        PuyoColor::OJAMA => '#',
        _ => '.',
    }
}

fn parse_field(v: &Value) -> Res<CoreField> {
    let rows = v.as_array().filter(|r| r.len() == 13).ok_or("field must have 13 rows")?;
    let mut field = CoreField::new();
    for (i, row) in rows.iter().enumerate() {
        let row: Vec<char> = row.as_str().unwrap_or("").chars().collect();
        if row.len() != 6 {
            return Err("each row must have 6 cells".into());
        }
        for (x, c) in row.iter().enumerate() {
            field.field_mut().set_color(x + 1, 13 - i, color(*c)?);
        }
    }
    field.update_height();
    Ok(field)
}

fn parse_queue(v: &Value) -> Res<Vec<Kumipuyo>> {
    let mut queue = vec![];
    for item in v.as_array().ok_or("queue must be an array")? {
        let s: Vec<char> = item.as_str().unwrap_or("").chars().collect();
        if s.len() != 2 || s.iter().any(|c| !"RYGB".contains(*c)) {
            return Err("each queue item must be 2 chars of R/Y/G/B".into());
        }
        queue.push(Kumipuyo::new(color(s[0])?, color(s[1])?));
    }
    if queue.is_empty() {
        return Err("queue is empty".into());
    }
    Ok(queue)
}

fn int(v: &Value, key: &str) -> i64 {
    v[key].as_i64().unwrap_or(0)
}

fn flag(v: &Value, key: &str) -> bool {
    v[key].as_bool().unwrap_or(false)
}

/// 盤面のぷよの数(おじゃまがあれば None)から、何手目かを推し量る。序盤のテンプレと序盤の全消しの判断に使う
fn guess_tumo_index(field: &CoreField, queue: &[Kumipuyo]) -> usize {
    let mut count = 0;
    for x in 1..=6 {
        for y in 1..=field.height(x) {
            if !field.is_normal_color(x, y) {
                return 100;
            }
            count += 1;
        }
    }
    // テンプレは2組以上見えている時だけ引ける
    if count % 2 == 0 && queue.len() >= 2 { count / 2 } else { 100 }
}

fn state(field: CoreField, queue: Vec<Kumipuyo>, frame: usize, carry: usize, fixed_ojama: usize, chain: usize, tumo_index: usize) -> PlayerState {
    PlayerState::new(frame, field, queue, 0, carry, fixed_ojama, 0, chain, tumo_index, None)
}

// ---- 出力の組み立て ----

fn rows(field: &CoreField) -> Vec<String> {
    (1..=13).rev().map(|y| (1..=6).map(|x| letter(field.color(x, y))).collect()).collect()
}

/// 置き場所・着地するマス・置いた後の盤面を out に入れ、この手で起きる (連鎖数, 全消しか) を返す
fn put_placement(out: &mut Value, field: &CoreField, d: &Decision, pair: &Kumipuyo) -> (usize, bool) {
    let (x, cx) = (d.axis_x(), d.child_x());
    let (mut ay, mut cy) = (field.height(x), field.height(cx));
    match d.rot() {
        0 => cy = ay + 1,
        2 => ay = cy + 1,
        _ => {}
    }
    let mut after = field.clone();
    after.drop_kumipuyo(d, pair);
    let result = after.es_simulate();
    out["x"] = json!(x - 1);
    out["r"] = json!(DIRECTIONS[d.rot()]);
    out["axis"] = json!([x - 1, ay]);
    out["child"] = json!([cx - 1, cy]);
    out["field_after"] = json!(rows(&after));
    out["chain_after"] = json!({"count": result.chain, "score": result.score});
    out["form"] = Value::Null;
    (result.chain, result.chain > 0 && after.is_zenkeshi())
}

#[derive(Clone, Copy, Default)]
struct Fire {
    count: usize,
    score: usize,
    frame: usize,
    x: usize,
    r: usize,
}

impl Fire {
    fn json(&self, target_point: i64) -> Value {
        json!({"count": self.count, "score": self.score, "garbage": self.score as i64 / target_point,
               "x": self.x, "r": DIRECTIONS[self.r], "frame": self.frame})
    }
}

/// 見えている組ぷよで撃てる連鎖を (今すぐ, 最大, 3連鎖以下) に集める
fn collect_fires(field: &CoreField, queue: &[Kumipuyo], depth: usize, first: Option<(usize, usize)>, best: &mut [Fire; 3]) {
    let mut children = vec![];
    Plan::iterate_available_plans(field, &vec![queue[depth].clone()], 1, &mut |plan: &Plan| {
        let d = plan.first_decision();
        let (x, r) = first.unwrap_or((d.axis_x() - 1, d.rot()));
        if plan.chain() == 0 {
            children.push((plan.field().clone(), (x, r)));
            return;
        }
        let fire = Fire { count: plan.chain(), score: plan.score(), frame: depth, x, r };
        let hits = [depth == 0, true, plan.chain() < MAIN_CHAIN_COUNT];
        for (b, hit) in best.iter_mut().zip(hits) {
            if hit && fire.score > b.score {
                *b = fire;
            }
        }
    });
    if depth + 1 < queue.len() {
        for (child, root) in children {
            collect_fires(&child, queue, depth + 1, Some(root), best);
        }
    }
}

fn analyze_field(field: &CoreField, queue: &[Kumipuyo], target_point: i64) -> Value {
    let mut best = [Fire::default(); 3];
    collect_fires(field, &queue[..queue.len().min(3)], 0, None, &mut best);

    // 将来の本線の見込み: ghoti が相手の本線を見積もるのと同じ探し方(3個まで足して起きる最大の連鎖)
    let mut potential = (0, 0);
    detect_by_drop(field, &[false; 8], PurposeForFindingRensa::ForFire, 3, 12, |mut f: CoreField, _: &ColumnPuyoList| {
        let r = f.es_simulate();
        potential = potential.max((r.score, r.chain));
    });

    // 1個置くと連鎖が起きる所
    let mut points = vec![];
    for x in 1..=6 {
        let y = field.height(x);
        if y >= 12 {
            continue;
        }
        for c in [PuyoColor::RED, PuyoColor::YELLOW, PuyoColor::GREEN, PuyoColor::BLUE] {
            let mut f = field.clone();
            f.drop_puyo_on_with_max_height(x, c, 13);
            let r = f.es_simulate();
            if r.chain > 0 {
                points.push((r.score, json!({"x": x - 1, "y": y, "color": letter(c).to_string(), "count": r.chain, "score": r.score})));
            }
        }
    }
    points.sort_by(|a, b| b.0.cmp(&a.0));
    json!({
        "immediate": best[0].json(target_point), "max": best[1].json(target_point), "harass": best[2].json(target_point),
        "potential": potential.0, "potential_chain": potential.1, "garbage_max": best[1].score as i64 / target_point,
        "fire_points": points.into_iter().map(|p| p.1).collect::<Vec<_>>(),
    })
}

// ---- 各モード ----

fn has_placement(field: &CoreField, pair: &Kumipuyo) -> bool {
    let mut found = false;
    Plan::iterate_available_plans(field, &vec![pair.clone()], 1, &mut |_: &Plan| found = true);
    found
}

/// ghoti の説明("eval: 123"・"fire: 4840\n…")から評価値を取り出す
fn eval_of(log: &str) -> i64 {
    let first = log.lines().next().unwrap_or("");
    first.split(':').nth(1).and_then(|s| s.trim().parse().ok()).unwrap_or(0)
}

fn handle(ai: &BeamSearchAI, think_frame: usize, req: &Value) -> Res<Value> {
    let mode = req["mode"].as_str().unwrap_or("build");
    let target_point = req["target_point"].as_i64().unwrap_or(DEFAULT_TARGET_POINT).max(1);
    let start = Instant::now();
    if mode == "analyze" {
        let mut out = analyze_field(&parse_field(&req["field"])?, &parse_queue(&req["queue"])?, target_point);
        out["ms"] = json!(start.elapsed().as_millis() as u64);
        return Ok(out);
    }
    if mode != "build" && mode != "battle" {
        return Err(format!("unknown mode: {mode}"));
    }

    let battle = mode == "battle";
    let me = if battle { &req["self"] } else { req };
    let field = parse_field(&me["field"])?;
    let queue = parse_queue(&me["queue"])?;
    if !has_placement(&field, &queue[0]) {
        return Err("no valid placement".into());
    }
    let tumo_index = guess_tumo_index(&field, &queue);
    let mut my_frame = tumo_index * FRAMES_PER_MOVE;
    let mut attack = int(me, "attack").max(0) as usize; // 自分に降る予告
    let carry = int(me, "bonus").max(0) as usize + int(me, "carry").max(0) as usize + if flag(me, "all_clear") { ALL_CLEAR_SCORE } else { 0 };
    let mut out = json!({});

    let ej = &req["enemy"];
    let enemy = if battle && ej.get("field").is_some() {
        let mut enemy_field = parse_field(&ej["field"])?;
        let enemy_queue = parse_queue(&ej["queue"])?;
        let mut enemy_carry = int(ej, "bonus").max(0) as usize + if flag(ej, "all_clear") { ALL_CLEAR_SCORE } else { 0 };
        let mut enemy_frame = my_frame;
        let mut chain = 0;
        if int(ej, "attack_frame") > 0 {
            // 相手が連鎖中: 発火直前の盤面から連鎖を再現できれば、それを「今1連鎖目」の盤面として渡す
            let before = if ej.get("chain_field").is_some() { parse_field(&ej["chain_field"])? } else { enemy_field.clone() };
            let result = before.clone().es_simulate();
            if result.chain > 0 {
                enemy_field = before;
                chain = 1;
                enemy_carry = if flag(ej, "chain_bonus") { ALL_CLEAR_SCORE } else { 0 };
                let garbage = (result.score + enemy_carry) / 70;
                // ghoti は連鎖の点から降る量を自分で足すので、予告と二重に数えない
                attack = attack.saturating_sub(garbage);
                out["incoming"] = json!(garbage + attack);
                out["incoming_chain"] = json!(result.chain);
                out["incoming_source"] = json!("replay");
                // ghoti は「相手の時刻 + 連鎖の長さ」を連鎖が終わる時刻とみなす。残りの手数に合うように相手の時刻を決める
                let remaining = ej["attack_frame_est"].as_i64().map_or(result.frame, |n| n.max(0) as usize * FRAMES_PER_MOVE);
                if my_frame + remaining < result.frame {
                    my_frame = result.frame - remaining; // 時刻は負にできないので、両方を後ろへずらす
                }
                enemy_frame = my_frame + remaining - result.frame;
            }
        }
        Some(state(enemy_field, enemy_queue, enemy_frame, enemy_carry, int(ej, "attack").max(0) as usize, chain, tumo_index))
    } else {
        None
    };

    let decision = ai.think(state(field.clone(), queue.clone(), my_frame, carry, attack, 0, tumo_index), enemy, Some(think_frame));
    let ms = start.elapsed().as_millis() as u64;
    let d = &decision.decisions[0];
    let (chain, all_clear) = put_placement(&mut out, &field, d, &queue[0]);
    out["ms"] = json!(ms);
    out["reason"] = json!(decision.log_output.replace('\n', " "));
    let eval = eval_of(&decision.log_output);
    if !battle {
        out["score"] = json!(eval);
        return Ok(out);
    }
    out["eval"] = json!(eval);
    let firing = decision.log_output.starts_with("fire"); // 見えている組で撃つと決めた(準備の手を含む)
    out["label"] = json!(match chain {
        _ if all_clear => "all_clear",
        0 if firing => "prepare",
        0 if attack > 0 || out.get("incoming").is_some() => "accept",
        0 => "build",
        c if c >= MAIN_CHAIN_COUNT => "main",
        _ => "harass",
    });
    if firing {
        out["plan_steps"] = json!(decision.decisions.len());
    }
    out["self"] = analyze_field(&field, &queue, target_point);
    if ej.get("field").is_some() {
        out["enemy"] = analyze_field(&parse_field(&ej["field"])?, &parse_queue(&ej["queue"])?, target_point);
    }
    Ok(out)
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let think_frame = args.iter().position(|a| a == "--think-frame").and_then(|i| args.get(i + 1)?.parse().ok()).unwrap_or(0);
    let ai = BeamSearchAI::new();
    let stdout = std::io::stdout();
    let send = |v: Value| {
        let mut out = stdout.lock();
        let _ = writeln!(out, "{v}");
        let _ = out.flush();
    };
    send(json!({"ready": true}));
    for line in std::io::stdin().lock().lines() {
        let Ok(line) = line else { break };
        // PowerShell などが先頭に付けることのある BOM は読み飛ばす
        let line = line.trim_start_matches('\u{feff}').trim();
        if line.is_empty() {
            continue;
        }
        if line == "quit" {
            break;
        }
        // ghoti の中で止まっても(panic)、エラーを答えて次の要求を待つ
        let answer = catch_unwind(AssertUnwindSafe(|| {
            let req: Value = serde_json::from_str(line).map_err(|e| e.to_string())?;
            handle(&ai, think_frame, &req)
        }));
        send(match answer {
            Ok(Ok(v)) => v,
            Ok(Err(e)) => json!({"error": e}),
            Err(_) => json!({"error": "ghoti panicked"}),
        });
    }
}
