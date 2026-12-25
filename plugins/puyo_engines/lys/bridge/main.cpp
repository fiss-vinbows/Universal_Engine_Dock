// lys (https://github.com/citrus610/lys, MIT License) を Universal Engine Dock のぷよの規格で動かすブリッジ。
//
// 規格は docs/ENGINE_SPEC.md の「4. ぷよの規格」。lys 本体(upstream/)は配布元のまま変えず、ここでは
// 入出力の変換だけを行う。lys の考え方に合わせるために補っている所は2つ:
//   1. lys は組ぷよが3組以上ないと探索しない(空の結果を返す)。2組しか見えていない時は、3組目を
//      全10通り補って考えさせ、最も多く選ばれた置き場所を使う
//   2. lys は対戦の判断の途中で標準出力に文字を書く("try harass")。JSON と混ざると通信が壊れるので、
//      標準出力の本物は手元に残し、printf の行き先は標準エラーへ付け替える

#include <climits>
#include <cstdio>
#include <iostream>
#include <map>
#include <optional>
#include <string>
#include <io.h>
#include <fcntl.h>

#include "../upstream/ai/ai.h"

constexpr i32 DEFAULT_TARGET_POINT = 70;  // おじゃま1個に必要な点
constexpr i32 MAIN_CHAIN_COUNT = 4;       // これ以上の連鎖を本線発火と表示する(ama のブリッジと同じ)

static const char* direction_name(Direction::Type r)
{
    switch (r) {
    case Direction::Type::UP: return "UP";
    case Direction::Type::RIGHT: return "RIGHT";
    case Direction::Type::DOWN: return "DOWN";
    case Direction::Type::LEFT: return "LEFT";
    }
    return "UP";
}

// ---- 入力の解釈 ----

static Field parse_field(const json& rows)
{
    if (!rows.is_array() || rows.size() != 13) throw std::runtime_error("field must have 13 rows");
    Field field;
    for (i32 i = 0; i < 13; ++i) {
        const std::string row = rows[i].get<std::string>();
        if (row.size() != 6) throw std::runtime_error("each row must have 6 cells");
        for (i32 x = 0; x < 6; ++x) {
            const Cell::Type c = Cell::from_char(row[x]);
            if (c != Cell::Type::NONE) field.set_cell(x, 12 - i, c);
        }
    }
    return field;
}

static std::vector<Cell::Pair> parse_queue(const json& items)
{
    std::vector<Cell::Pair> queue;
    for (const auto& item : items) {
        const std::string s = item.get<std::string>();
        if (s.size() != 2) throw std::runtime_error("each queue item must have 2 chars");
        const Cell::Type a = Cell::from_char(s[0]);
        const Cell::Type b = Cell::from_char(s[1]);
        if (a >= Cell::Type::GARBAGE || b >= Cell::Type::GARBAGE) throw std::runtime_error("queue must consist of R/Y/G/B");
        queue.push_back({ a, b });
    }
    if (queue.empty()) throw std::runtime_error("queue is empty");
    return queue;
}

// ---- 出力の組み立て ----

static json field_rows(Field& field)
{
    json rows = json::array();
    for (i32 y = 12; y >= 0; --y) {
        std::string row;
        for (i32 x = 0; x < 6; ++x) row.push_back(Cell::to_char(field.get_cell(x, y)));
        rows.push_back(row);
    }
    return rows;
}

// 置き場所と着地するマス、置いた後の盤面を out に入れ、この手で起きる連鎖を返す
static Chain::Score put_placement(Field field, const Move::Placement& p, const Cell::Pair& pair, json& out)
{
    u8 h[6];
    field.get_heights(h);
    const i32 cx = p.x + Direction::get_offset_x(p.r);
    i32 axis_y = h[p.x];
    i32 child_y = h[cx];
    if (p.r == Direction::Type::UP) child_y = axis_y + 1;
    if (p.r == Direction::Type::DOWN) axis_y = child_y + 1;
    out["x"] = p.x;
    out["r"] = direction_name(p.r);
    out["axis"] = { p.x, axis_y };
    out["child"] = { cx, child_y };

    field.drop_pair(p.x, p.r, pair);
    auto mask = field.pop();
    const auto chain = Chain::get_score(mask);
    out["field_after"] = field_rows(field);
    out["chain_after"] = { {"count", chain.count}, {"score", chain.score} };
    return chain;
}

// ---- 凝視(見えている組ぷよで撃てる連鎖) ----

struct Fire
{
    i32 count = 0;
    i32 score = 0;
    i32 frame = 0;
    bool all_clear = false;
    Move::Placement first;
};

static void collect_fires(Field& field, const std::vector<Cell::Pair>& queue, size_t depth, const Move::Placement* first,
                          Fire& immediate, Fire& max, Fire& harass)
{
    auto placements = Move::generate(field, queue[depth].first == queue[depth].second);
    for (i32 i = 0; i < placements.get_size(); ++i) {
        const Move::Placement p = placements[i];
        const Move::Placement& root = first ? *first : p;
        Field child = field;
        child.drop_pair(p.x, p.r, queue[depth]);
        auto mask = child.pop();
        if (child.get_height(2) > 11) continue;
        const auto chain = Chain::get_score(mask);
        if (chain.count > 0) {
            const Fire f = { chain.count, chain.score, static_cast<i32>(depth), child.is_empty(), root };
            if (f.score > max.score) max = f;
            if (depth == 0 && f.score > immediate.score) immediate = f;
            if (f.count < MAIN_CHAIN_COUNT && f.score > harass.score) harass = f;
            continue;  // 撃った後の盤面は続けて読まない(1つの連鎖の大きさを見るため)
        }
        if (depth + 1 < queue.size()) collect_fires(child, queue, depth + 1, &root, immediate, max, harass);
    }
}

static json fire_json(const Fire& f, i32 target_point)
{
    return { {"count", f.count}, {"score", f.score}, {"garbage", f.score / target_point}, {"x", f.first.x},
             {"r", direction_name(f.first.r)}, {"frame", f.frame}, {"all_clear", f.all_clear} };
}

static json analyze_field(Field field, std::vector<Cell::Pair> queue, i32 target_point)
{
    if (queue.size() > 3) queue.resize(3);  // 読む手数を抑える
    Fire immediate, max, harass;
    collect_fires(field, queue, 0, nullptr, immediate, max, harass);

    // 1個置くと連鎖が起きる所
    std::vector<json> fire_points;
    for (i32 x = 0; x < 6; ++x) {
        const i32 y = field.get_height(x);
        if (y >= 12) continue;
        for (i32 c = 0; c < 4; ++c) {
            Field f = field;
            f.drop_puyo(x, Cell::Type(c));
            auto mask = f.pop();
            const auto chain = Chain::get_score(mask);
            if (chain.count > 0) {
                fire_points.push_back({ {"x", x}, {"y", y}, {"color", std::string(1, Cell::to_char(Cell::Type(c)))},
                                        {"count", chain.count}, {"score", chain.score} });
            }
        }
    }
    std::sort(fire_points.begin(), fire_points.end(), [](const json& a, const json& b) { return a["score"] > b["score"]; });

    const auto potential = Detect::detect(field).main.chain;  // lys 自身の「組んでいる連鎖」の見積もり
    return { {"immediate", fire_json(immediate, target_point)}, {"max", fire_json(max, target_point)},
             {"harass", fire_json(harass, target_point)}, {"potential", potential.score},
             {"potential_chain", potential.count}, {"garbage_max", max.score / target_point}, {"fire_points", fire_points} };
}

// ---- 思考 ----

static bool can_place(Field field, const Move::Placement& p, const Cell::Pair& pair)
{
    auto placements = Move::generate(field, false);
    for (i32 i = 0; i < placements.get_size(); ++i) {
        if (placements[i].x == p.x && placements[i].r == p.r) return true;
    }
    return false;
}

// think(queue) を呼ぶ。2組以下しか見えていない時は、3組目までを全通り補って多数決にする
template <typename Think>
static AI::Result think_with_queue(const std::vector<Cell::Pair>& queue, Think think)
{
    if (queue.size() >= 3) return think(std::vector<Cell::Pair>(queue.begin(), queue.begin() + 3));

    std::map<std::pair<i32, i32>, std::pair<i32, AI::Result>> votes;
    for (i32 a = 0; a < 4; ++a) {
        for (i32 b = a; b < 4; ++b) {
            auto q = queue;
            while (q.size() < 3) q.push_back({ Cell::Type(a), Cell::Type(b) });
            const auto r = think(q);
            auto& v = votes[{ r.placement.x, static_cast<i32>(r.placement.r) }];
            v.first += a == b ? 1 : 2;  // 違う2色の組は、同じ色の組の2倍出る
            if (r.eval > v.second.eval || v.first <= 2) v.second = r;
        }
    }
    const auto best = std::max_element(votes.begin(), votes.end(), [](const auto& l, const auto& r) {
        return std::pair(l.second.first, l.second.second.eval) < std::pair(r.second.first, r.second.second.eval);
    });
    return best->second.second;
}

static i64 now_ms()
{
    return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

static json handle_build(const json& req)
{
    Field field = parse_field(req.at("field"));
    const auto queue = parse_queue(req.at("queue"));
    const i64 t0 = now_ms();
    const auto result = think_with_queue(queue, [&](std::vector<Cell::Pair> q) { return AI::think_1p(field, q); });
    if (!can_place(field, result.placement, queue[0])) return { {"error", "no valid placement"} };
    json out;
    put_placement(field, result.placement, queue[0], out);
    out["score"] = result.eval;
    out["form"] = nullptr;
    out["ms"] = now_ms() - t0;
    return out;
}

static json handle_analyze(const json& req)
{
    const i64 t0 = now_ms();
    json out = analyze_field(parse_field(req.at("field")), parse_queue(req.at("queue")), req.value("target_point", DEFAULT_TARGET_POINT));
    out["ms"] = now_ms() - t0;
    return out;
}

static json handle_battle(const json& req)
{
    const i32 target_point = std::max(1, req.value("target_point", DEFAULT_TARGET_POINT));
    const json& sj = req.at("self");
    const json& ej = req.at("enemy");
    Field field = parse_field(sj.at("field"));
    const auto queue = parse_queue(sj.at("queue"));
    const bool mixed = !ej.contains("field");  // 相手がぷよでない異種戦

    AI::Data data;
    data.target = target_point;
    data.bonus = sj.value("bonus", 0);
    data.all_clear = sj.value("all_clear", false);  // lys が自分で30個ぶんを足すので、bonus には足さない

    AI::Enemy enemy;
    json replay;
    // 要求の attack は「そのプレイヤーに降る量」、lys の enemy.attack は「相手が自分に送る量」なので、自分側の値を使う
    enemy.attack = std::max(0, sj.value("attack", 0) - ej.value("attack", 0));
    enemy.attack_frame = ej.value("attack_frame", 0);
    if (!mixed) {
        enemy.field = parse_field(ej.at("field"));
        enemy.queue = parse_queue(ej.at("queue"));
        enemy.all_clear = ej.value("all_clear", false);
        if (enemy.attack_frame > 0) {
            // 相手が連鎖中: 発火直前の盤面から連鎖を再現できれば、着弾する合計の量を使う(予告の数は途中の値)
            Field f = ej.contains("chain_field") ? parse_field(ej.at("chain_field")) : enemy.field;
            auto mask = f.pop();
            const auto chain = Chain::get_score(mask);
            if (chain.count > 0) {
                const i32 bonus = ej.value("chain_bonus", false) ? 30 * target_point : 0;
                const i32 garbage = (chain.score + bonus) / target_point;
                enemy.attack = std::max(enemy.attack, garbage);
                enemy.attack_frame = std::clamp(chain.count / 2, 1, 4);
                enemy.field = f;  // 連鎖が終わった後の盤面で、埋まり方・大きさを見る
                replay = { {"garbage", garbage}, {"count", chain.count} };
            }
            enemy.attack_frame = std::max(0, ej.value("attack_frame_est", enemy.attack_frame));
        }
    }

    const i64 t0 = now_ms();
    const auto result = think_with_queue(queue, [&](std::vector<Cell::Pair> q) { return AI::think_2p(field, q, data, enemy); });
    if (!can_place(field, result.placement, queue[0])) return { {"error", "no valid placement"} };

    json out;
    const auto chain = put_placement(field, result.placement, queue[0], out);
    out["eval"] = result.eval;
    out["form"] = nullptr;
    Field after = parse_field(out["field_after"]);
    if (chain.count > 0 && after.is_empty()) out["label"] = "all_clear";
    else if (chain.count >= MAIN_CHAIN_COUNT) out["label"] = "main";
    else if (chain.count > 0) out["label"] = "harass";
    else out["label"] = enemy.attack > 0 ? "accept" : "build";
    if (!replay.is_null()) {
        out["incoming"] = replay["garbage"];
        out["incoming_chain"] = replay["count"];
        out["incoming_source"] = "replay";
    }
    out["ms"] = now_ms() - t0;
    out["self"] = analyze_field(field, queue, target_point);
    if (!mixed) out["enemy"] = analyze_field(parse_field(ej.at("field")), enemy.queue, target_point);
    return out;
}

int main()
{
    // 本物の標準出力を複製して残し、printf・cout の行き先(1番)は標準エラーへ
    std::fflush(stdout);
    FILE* reply = _fdopen(_dup(1), "wb");
    _dup2(2, 1);
    const auto send = [&](const json& message) {
        const std::string text = message.dump() + "\n";
        std::fwrite(text.data(), 1, text.size(), reply);
        std::fflush(reply);
    };

    send({ {"ready", true} });
    std::string line;
    while (std::getline(std::cin, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        // PowerShell などが先頭に付けることのある BOM は読み飛ばす
        if (line.rfind("\xef\xbb\xbf", 0) == 0) line.erase(0, 3);
        if (line.empty()) continue;
        if (line == "quit") break;
        try {
            const json req = json::parse(line);
            const std::string mode = req.value("mode", "build");
            if (mode == "build") send(handle_build(req));
            else if (mode == "analyze") send(handle_analyze(req));
            else if (mode == "battle") send(handle_battle(req));
            else send({ {"error", "unknown mode: " + mode} });
        } catch (const std::exception& e) {
            send({ {"error", e.what()} });
        }
    }
    return 0;
}
