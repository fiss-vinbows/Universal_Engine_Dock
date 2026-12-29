// lemon-tea-2(citrus610、MIT License)を、Universal Engine Dock の TBP で動かす入出力部。
//
// 配布元にも tbp/main.cpp があるが、次の点で本体とつながらないため、入出力と探索の進め方だけを書き直した。
// bot/ と lib/ は配布元のまま使う(build.ps1 が upstream/ に取得する)。読みの進め方は配布元の Search::think に沿う。
//  - start の randomizer(袋の残り)を必須にしていて、送られてこないと例外で落ちる → ここで NEXT から推定する
//  - 読みが 5 手に届く前に suggest が来ると終了する → 短く待ち、それでも浅ければ今の最善手を返す
//  - 知らないメッセージを start とみなす → 無視する
//  - 置く所が無くなった局面で、空の層の先頭を読む → 探索を止める

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <iostream>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "lib/nlohmann/json.hpp"
#include "bot/search.h"

using namespace LemonTea;
using nlohmann::json;
using Clock = std::chrono::steady_clock;

namespace
{

constexpr int READY_DEPTH = 5;                             // 配布元が手を返してよいとする読みの深さ
constexpr auto READY_WAIT = std::chrono::milliseconds(80); // 浅い時に待つ上限(本体は約0.1秒ごとに聞く)
constexpr int MAX_DEPTH = 40;                              // 見えない先を延々と読み続けて CPU を使わないための上限
constexpr int MAX_ROWS = 22;                               // 配布元の置き場所の表は高さ25まで。はみ出さない範囲に切る

const char* const ORIENTATIONS[4] = { "north", "east", "south", "west" };

PieceType to_piece(const json& value)
{
    if (value.is_string() && value.get_ref<const std::string&>().size() == 1) {
        for (int i = 0; i < 7; ++i) {
            if (convert_piece_to_str(PieceType(i)) == value.get_ref<const std::string&>()[0]) {
                return PieceType(i);
            }
        }
    }
    return PIECE_NONE;
}

// 袋の残り bag から、並び pieces を引く前の袋に戻す
Bag rewind_bag(Bag bag, const std::vector<PieceType>& pieces)
{
    for (int i = int(pieces.size()) - 1; i >= 0; --i) {
        bag.deupdate(pieces[i]);
    }
    return bag;
}

// 袋から p を引く。袋に無いミノなら、袋の切れ目を見誤っているので新しい袋とみなす
void draw(Bag& bag, PieceType p)
{
    if (!bag.data[p]) {
        bag = Bag();
    }
    bag.update(p);
}

struct Position
{
    Board board;
    PieceType hold = PIECE_NONE;
    std::vector<PieceType> queue; // 操作ミノ + NEXT
    Bag after;                    // 見えている最後のミノを引いた後の袋
    int b2b = 0;
    int ren = 0;
};

// 前の局面が分からない時に、NEXT の並びだけから袋を推定する
Bag guess_bag(const std::vector<PieceType>& queue)
{
    for (int first = 7; first >= 1; --first) { // 最初の袋に残っているミノの数
        bool ok = true;
        bool used[7] = { false };
        int left = first;
        for (PieceType p : queue) {
            if (left == 0) {
                memset(used, false, sizeof(used));
                left = 7;
            }
            if (used[p]) {
                ok = false;
                break;
            }
            used[p] = true;
            --left;
        }
        if (!ok) {
            continue;
        }
        Bag bag;
        if (left > 0) {
            for (int i = 0; i < 7; ++i) {
                bag.data[i] = !used[i];
            }
        }
        return bag;
    }
    return Bag(); // 袋の順に合わない並び(画面の読み違いなど)
}

// 前の局面の NEXT と重なっていれば、袋の続きを数える
Bag track_bag(const Position& old, const std::vector<PieceType>& queue, bool fresh)
{
    for (int shift = 0; shift <= 3; ++shift) {
        const int overlap = int(old.queue.size()) - shift;
        const int same = std::min(overlap, int(queue.size()));
        if (same < 3 || !std::equal(queue.begin(), queue.begin() + same, old.queue.begin() + shift)) {
            continue;
        }
        Bag bag = rewind_bag(old.after, std::vector<PieceType>(old.queue.begin() + shift + same, old.queue.end()));
        for (int i = same; i < int(queue.size()); ++i) {
            draw(bag, queue[i]);
        }
        return bag;
    }
    if (fresh) { // 局の始まり。袋は最初から
        Bag bag;
        for (PieceType p : queue) {
            draw(bag, p);
        }
        return bag;
    }
    return guess_bag(queue);
}

// 局面を渡されてから、次の局面が来るまで読み続ける
class Engine
{
public:
    Engine() : worker([this] { this->run(); }) {}

    ~Engine()
    {
        this->quit = true;
        {
            std::lock_guard<std::mutex> lk(this->mutex);
        }
        this->wake.notify_all();
        this->worker.join();
    }

    void set(const Position& pos)
    {
        auto lk = this->acquire();
        this->active = false;
        if (pos.queue.size() < 2) { // 配布元の探索は、ミノが2つ以上見えていることを前提にしている
            return;
        }
        Board board = pos.board;
        std::vector<PieceType> queue = pos.queue;
        Bag bag = rewind_bag(pos.after, pos.queue);
        this->search.init(board, pos.hold, queue, bag, pos.b2b, pos.ren);
        this->pre = 0;
        this->next = 1;
        this->index = 0;
        this->width = SEARCH_WIDTH;
        this->forecast = false;
        this->depth = 1;
        this->count = int(this->search.candidate.size());
        this->began = Clock::now();
        this->thinking = !this->search.candidate.empty();
        this->active = true;
        lk.unlock();
        this->wake.notify_all();
    }

    // 新しく見えた NEXT を足す。足せたら true。
    // ミノが出た直後に NEXT が届き、すぐ手を聞かれることがある。ここで読み直すと、出現を待つ間の読み(約0.1秒)を捨ててしまう。
    // 見えている分を読み終えて先を推測している時は、推測のまま続け、次の手番から使う(配布元も次の play まで使わない)
    bool add_piece(PieceType p)
    {
        auto lk = this->acquire();
        if (!this->active) {
            return false;
        }
        if (!this->forecast) {
            this->search.queue.push_back(p);
        }
        return true;
    }

    void stop()
    {
        auto lk = this->acquire();
        this->active = false;
    }

    json suggest()
    {
        const auto until = Clock::now() + READY_WAIT;
        auto lk = this->acquire();
        while (this->active && this->thinking && this->depth < READY_DEPTH && Clock::now() < until) {
            lk.unlock();
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
            lk = this->acquire();
        }

        json moves = json::array();
        if (this->active && !this->search.candidate.empty()) {
            Candidate best;
            Search::pick(this->search.root, this->search.candidate, 0, best);
            if (best.placement.type == PIECE_NONE) { // 高さの条件に合う手が無い時も、最も読んだ手を返す
                best = *std::max_element(this->search.candidate.begin(), this->search.candidate.end(),
                    [] (const Candidate& a, const Candidate& b) { return a.visit < b.visit; });
            }
            const Piece& p = best.placement;
            Board board = this->search.root.state.board;
            moves.push_back({
                { "location", {
                    { "type", std::string(1, convert_piece_to_str(p.type)) },
                    { "orientation", ORIENTATIONS[p.rotation] },
                    { "x", int(p.x) },
                    { "y", int(p.y) },
                } },
                { "spin", board.is_tspin(best.placement) ? "full" : "none" },
            });
        }
        const double sec = std::max(1e-3, std::chrono::duration<double>(Clock::now() - this->began).count());
        return {
            { "type", "suggestion" },
            { "moves", moves },
            { "move_info", { { "nodes", this->count }, { "nps", this->count / sec }, { "depth", this->depth } } },
        };
    }

private:
    // 探索スレッドは鍵をすぐ取り直すので、待っていることを知らせて譲らせる
    std::unique_lock<std::mutex> acquire()
    {
        ++this->waiting;
        std::unique_lock<std::mutex> lk(this->mutex);
        --this->waiting;
        return lk;
    }

    void run()
    {
        while (!this->quit) {
            if (this->waiting > 0) {
                std::this_thread::yield();
                continue;
            }
            std::unique_lock<std::mutex> lk(this->mutex);
            this->wake.wait(lk, [this] { return this->quit || (this->active && this->thinking); });
            for (int i = 0; i < 16 && !this->quit && this->thinking && this->waiting == 0; ++i) {
                this->think();
            }
        }
    }

    // 配布元の Search::think と同じ進め方。次の層が空の時に止める所だけ違う
    void think()
    {
        Layer& parents = this->search.layer[this->pre];
        Layer& children = this->search.layer[this->next];
        Node& parent = parents.data[this->index];
        if (this->forecast) {
            this->search.expand_forecast(parent, children, this->width, this->count);
        }
        else {
            this->search.expand(parent, children, this->width, this->count);
        }
        ++this->search.candidate[parent.index].visit;
        if (++this->index < int(parents.data.size())) {
            return;
        }

        this->index = 0;
        ++this->depth;
        parents.clear();
        if (children.data.empty() || this->depth >= MAX_DEPTH) {
            this->thinking = false;
            return;
        }

        const auto better = [] (const Node& a, const Node& b) { return b < a; };
        if (int(children.data.size()) == this->width) {
            std::sort_heap(children.data.begin(), children.data.end(), better);
        }
        else {
            std::sort(children.data.begin(), children.data.end(), better);
            children.data.resize(children.data.size() - children.data.size() * SEARCH_WIDTH_PRUNE / 100);
        }
        if (!this->forecast) {
            const State& s = children.data[0].state;
            this->width = SEARCH_WIDTH;
            if ((s.current != PIECE_NONE) + (s.hold != PIECE_NONE) == 1 && int(this->search.queue.size()) <= s.next) {
                this->width = SEARCH_WIDTH_FORECAST;
                this->forecast = true;
            }
        }
        std::swap(this->pre, this->next);
    }

    std::mutex mutex;
    std::condition_variable wake;
    std::atomic<int> waiting = 0;
    std::atomic<bool> quit = false;
    bool active = false;   // 局面を渡されている
    bool thinking = false; // まだ読み進められる
    Search search;
    int pre = 0;
    int next = 1;
    int index = 0;
    int width = 0;
    int count = 0;
    int depth = 0;
    bool forecast = false;
    Clock::time_point began;
    std::thread worker; // ほかの変数ができてから動かすので最後に置く
};

bool read_start(const json& msg, Position& pos)
{
    Position out;
    for (const json& p : msg.at("queue")) {
        const PieceType type = to_piece(p);
        if (type == PIECE_NONE) {
            break; // 読めなかった枠より先は使わない
        }
        out.queue.push_back(type);
    }
    const json& rows = msg.at("board");
    bool empty = true;
    for (int y = 0; y < std::min(MAX_ROWS, int(rows.size())); ++y) {
        for (int x = 0; x < 10; ++x) {
            if (!rows[y].at(x).is_null()) {
                out.board[x] |= 1ULL << y;
                empty = false;
            }
        }
    }
    out.board.clear_line(); // 埋まった行が残った局面が来ることがある
    out.hold = to_piece(msg.value("hold", json()));
    out.ren = msg.value("combo", 0);
    out.b2b = msg.value("back_to_back", false) ? 1 : 0;
    out.after = track_bag(pos, out.queue, empty && out.hold == PIECE_NONE);
    pos = out;
    return true;
}

bool read_play(const json& msg, Position& pos)
{
    const json& loc = msg.at("move").at("location");
    const PieceType type = to_piece(loc.at("type"));
    int rotation = -1;
    for (int i = 0; i < 4; ++i) {
        if (loc.at("orientation") == ORIENTATIONS[i]) {
            rotation = i;
        }
    }
    if (type == PIECE_NONE || rotation < 0 || pos.queue.empty()) {
        return false;
    }
    Piece piece(int8_t(loc.at("x").get<int>()), int8_t(loc.at("y").get<int>()), type, PieceRotation(rotation));
    const PieceType other = pos.hold != PIECE_NONE ? pos.hold : (pos.queue.size() > 1 ? pos.queue[1] : PIECE_NONE);
    if ((type != pos.queue[0] && type != other) || pos.board.is_colliding(piece)) {
        return false;
    }

    State state;
    state.board = pos.board;
    state.current = pos.queue[0];
    state.hold = pos.hold;
    state.bag = rewind_bag(pos.after, pos.queue);
    state.next = 1;
    state.b2b = pos.b2b;
    state.ren = pos.ren;
    Lock lock;
    state.advance(piece, pos.queue, lock);

    // 残りの NEXT。袋の残り(after)は見えている最後のミノの後なので変わらない
    std::vector<PieceType> queue;
    if (state.current != PIECE_NONE) {
        queue.push_back(state.current);
    }
    queue.insert(queue.end(), pos.queue.begin() + state.next, pos.queue.end());
    pos.queue = queue;
    pos.board = state.board;
    pos.hold = state.hold;
    pos.b2b = state.b2b;
    pos.ren = state.ren;
    return true;
}

void send(const json& msg)
{
    std::cout << msg.dump() << std::endl; // endl で必ず送り出す
}

}

int main()
{
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    send({ { "type", "info" }, { "name", "Lemon Tea 2" }, { "version", "edc3915+ued2" }, { "author", "citrus610" },
           { "features", json::array() } });

    Engine engine;
    Position pos;
    std::string line;
    while (std::getline(std::cin, line)) {
        try {
            const json msg = json::parse(line);
            const std::string type = msg.value("type", "");
            if (type == "rules") {
                send({ { "type", "ready" } });
            }
            else if (type == "start") {
                read_start(msg, pos);
                engine.set(pos);
            }
            else if (type == "suggest") {
                send(engine.suggest());
            }
            else if (type == "play") {
                if (read_play(msg, pos)) {
                    engine.set(pos);
                }
                else {
                    engine.stop(); // 局面が食い違った。次の start まで手を返さない
                    std::cerr << "play を今の局面に当てはめられません: " << line << std::endl;
                }
            }
            else if (type == "new_piece") {
                const PieceType p = to_piece(msg.at("piece"));
                if (p != PIECE_NONE) {
                    pos.queue.push_back(p);
                    draw(pos.after, p);
                    if (!engine.add_piece(p)) {
                        engine.set(pos);
                    }
                }
            }
            else if (type == "stop") {
                engine.stop();
            }
            else if (type == "quit") {
                break;
            }
        }
        catch (const std::exception& e) {
            std::cerr << "読めないメッセージ: " << e.what() << std::endl;
        }
    }
    return 0;
}
