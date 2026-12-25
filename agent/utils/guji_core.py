"""古迹寻宝的规则与算法：认牌、算出牌顺序、选牌、选路。

只有纯计算，不碰截图和点击，方便离线测试。规则来自游戏内「玩法说明」和实测：
- 每回合 3 点魔法、4 张牌（龙葵每张 +1），没用完的魔法和护盾不留到下回合；
- 费用逐张 +1（0→1→2→3）时倍率 ×2、×3、×4，断开就从 ×1 重新算；万能牌前后接什么牌都算连上；
- 只有最前排敌人会行动；前排打光后，后排在同一回合立刻补上来，也会行动；单体牌打谁不能指定，实测是随机的。
"""
import re
from dataclasses import dataclass, field, replace

WILD = -1  # 万能牌的费用


@dataclass(frozen=True)
class Card:
    name: str
    cost: int = 0
    single: int = 0      # 单体伤害
    aoe: int = 0         # 前排群体伤害
    shield: int = 0
    buff: int = 0        # 本场伤害提升 %
    draw: int = 0        # 每回合多抽几张
    fetch: int = 0       # 当场抽几张
    mana: int = 0
    heal: int = 0        # 战后恢复
    coin: int = 0        # 古币加成 %
    stun: float = 0.0    # 定身、眩晕概率（估计值，游戏没写）
    summon: bool = False
    hold: float = 0.0    # 用一次就销毁的牌，收益超过这么多才值得用
    known: bool = True
    free: bool = False   # 刚拿到的新牌当回合免费，倍率仍按牌面费用算

    @property
    def attack(self):
        return self.single > 0 or self.aoe > 0


CARDS = {c.name: c for c in (
    Card("火椒", 0, buff=10),
    Card("防御", 0, shield=20),
    Card("野猪", 0, shield=20, summon=True),
    Card("云霜", 1),                      # 第二章的召唤灵：单体溅射、出红卡附带伤害，没细算
    Card("龙葵", 0, draw=1),
    Card("雷咒", 0, aoe=100),
    Card("突进", 0, single=300),
    Card("冲撞", 1, single=500),
    Card("飞砂", 1, aoe=220),
    Card("幻音", 1, aoe=200, stun=0.4),
    Card("中级防御", 1, shield=40),
    Card("辛香料", 1, buff=20),
    Card("恢复", 1, heal=20),
    Card("熊熊烈火", 2, aoe=300),
    Card("火焰", 2, single=700),
    Card("高级防御", 2, shield=60),
    Card("泰山", 2, aoe=270, stun=0.4),
    Card("甘霖", 2, heal=40),
    Card("龙鳞", 2, mana=3),
    Card("碧水穿云", 3, aoe=400),
    Card("南明离火", 3, single=900),
    Card("贪婪", WILD, coin=10),
    Card("小贪婪", WILD, coin=5),
    Card("金创药", WILD, heal=50),       # 当场回血，用一次就销毁
    Card("连诛", 1, single=450),          # 有几率再打别的敌人
    Card("轰炸", WILD, aoe=5000, hold=40),          # 消灭前排（首领除外），销毁
    Card("冰冻", WILD, aoe=1, stun=1.0, hold=25),   # 冻住前排一回合，销毁
    Card("米糕", 1, coin=20),                       # 气血上限 +30，销毁；没有单独的字段，借用古币的收益
    Card("灵水", 1, fetch=1),
    Card("灵泉", WILD, fetch=2, hold=5),            # 销毁
    Card("无相", 4, aoe=500),                       # 每回合只有 3 点魔法，一般打不出去
    Card("龙涎", 0, mana=1),
    Card("龙珠", WILD, mana=1),                     # 下一张牌少花 1 点魔法，按得 1 点魔法算
    Card("黄芪", 0, buff=5),                        # 召唤灵多生效 1 次
    Card("烤肉", 1, buff=3),                        # 暴击伤害 +10%
    Card("天香", 1, buff=5),                        # 本场单体溅射 +20%，按一点增伤估
    Card("玉露", WILD, coin=5),                     # 本次探索经验 +5%，销毁
    Card("鉴宝镜", 1, coin=10),
    Card("金印", 1),                      # 本次探索经验 +10%，销毁
)}

# 识别时常见的错字
ALIASES = {"贪楚": "贪婪", "贪梦": "贪婪", "小贪楚": "小贪婪", "幻昔": "幻音", "飞沙": "飞砂", "火淑": "火椒"}


def _similar(a, b):
    """同长度、只差一个字（至少 3 个字才允许）。"""
    return len(a) == len(b) >= 3 and sum(x != y for x, y in zip(a, b)) == 1


def find_card(name):
    name = re.sub(r"[^\u4e00-\u9fff]", "", name or "")
    name = ALIASES.get(name, name)
    if name in CARDS:
        return CARDS[name]
    near = [c for n, c in CARDS.items() if _similar(n, name)]
    return near[0] if len(near) == 1 else None


def parse_effect(text):
    """从牌面文字读数值，返回 Card 的字段。读不懂的部分忽略。"""
    text = re.sub(r"\s", "", text or "")
    out = {}

    def num(pattern, key):
        m = re.search(pattern, text)
        if m:
            out[key] = int(m.group(1))

    num(r"单体造成(\d+)", "single")
    num(r"(?:群体|全体|所有敌人)造成(\d+)", "aoe")
    num(r"获得(\d+)点护盾", "shield")
    num(r"^伤害提升(\d+)%", "buff")
    num(r"手牌数增加(\d+)", "draw")
    num(r"^(?:.{0,6}，)?抽(\d)张", "fetch")
    num(r"获得(\d+)点魔法", "mana")
    num(r"(?:恢复|治疗)(\d+)点(?:生命|气血)", "heal")
    num(r"获得(\d+)%古币", "coin")
    if ("定身" in text or "眩晕" in text) and out.get("aoe", 0) + out.get("single", 0):
        out["stun"] = 0.4 if "概率" in text else 1.0
    if "召唤灵" in text:
        out["summon"] = True
    return out


def make_card(name, text, cost=None):
    """认得的牌用固定数值；没见过的牌按牌面文字估，费用不明先当 1 费。"""
    card = find_card(name)
    if card:
        return card
    clean = re.sub(r"[^\u4e00-\u9fff]", "", name or "") or "未知"
    if cost is None:
        cost = WILD if "万能" in (text or "") else 1
    return Card(clean, cost, known=False, **parse_effect(text))


# ---------- 出牌 ----------

@dataclass
class Enemy:
    hp: float                 # 估计剩余血量
    atk: int = 0              # 本回合要打的伤害，0 表示这回合不打人
    x: int = 0                # 屏幕位置，用来判断先打谁
    alive: bool = True
    stun: float = 0.0


@dataclass
class Battle:
    hp: int = 300
    max_hp: int = 300
    mana: int = 3
    buff: int = 0
    shield: int = 0           # 本回合已有护盾
    last: int = None          # 上一张的费用，本回合还没出牌为 None
    mult: int = 0             # 当前倍率
    played: int = 0           # 本回合已出几张
    limit: int = 99           # 出到几张会被强制结束回合
    round: int = 1
    boar: int = 0             # 野猪剩余次数
    behind: float = 0.0       # 前排清空后，补上来的敌人预计打多少伤害；0 表示后面没人了
    enemies: list = field(default_factory=list)


# 下面几个权重用战斗模拟器比较过，单位都是「约等于多少点血」
DAMAGE_WORTH = 0.015      # 1 点伤害：敌人早死一点，后面少挨一点打
BUFF_WORTH = 0.18         # 1% 增伤，每个剩余回合
DRAW_WORTH = 5            # 多抽 1 张牌，每个剩余回合
FETCH_WORTH = 6           # 当场抽 1 张牌
KILL_WORTH = 8            # 打倒一个敌人：防止为了不让后排补上来，一直留着残血的不打
HEAL_WORTH = 0.2          # 战后恢复 1 点血
NODE_BUDGET = 60000
MAX_CASES = 3             # 单体牌目标随机，按几种不同的挨打顺序分别算再取平均


def chain(last, mult, cost):
    """返回出这张牌后的 (上一张费用, 倍率)。万能牌接谁都算连上，后面接谁也算连上。"""
    if cost == WILD or last == WILD or (last is not None and cost == last + 1):
        return cost, mult + 1
    return cost, 1


class Planner:
    """穷举本回合的出牌顺序，挑总收益最高的一种。每出一张都重新算，所以只用第一张。"""

    def __init__(self, battle: Battle):
        self.start = battle
        self.nodes = 0
        left = battle.hp / max(battle.max_hp, 1)
        # 血越少，掉血越疼
        self.pain = 1.0 + max(0.0, 0.6 - left) * 3
        self.turns = max(1.5, 4.5 - 0.5 * battle.round)  # 估计这场还要打几回合

    def best(self, cards):
        """返回 (要依次打出的下标列表, 得分)。列表为空表示直接结束回合。"""
        b = self.start
        count = len(b.enemies)
        self.orders = [tuple((i + k) % count for i in range(count))
                       for k in range(min(count, MAX_CASES))] or [()]
        start = (tuple(e.hp for e in b.enemies), tuple(e.stun for e in b.enemies))
        self.cards = cards
        self.top = (float("-inf"), ())
        self._walk(tuple(range(len(cards))), b.mana, b.last, b.mult, b.buff, b.boar,
                   b.shield, (start,) * len(self.orders), 0.0, b.played, ())
        return list(self.top[1]), self.top[0]

    def _final(self, shield, cases, bonus):
        b, total = self.start, 0.0
        for hps, stuns in cases:
            incoming = sum(e.atk * (1 - s) for e, h, s in zip(b.enemies, hps, stuns) if h > 0)
            worst = sum(e.atk for e, h in zip(b.enemies, hps) if h > 0)
            if not any(h > 0 for h in hps):
                incoming = worst = b.behind
            lost = max(0.0, incoming - shield)
            total -= lost * self.pain
            if worst - shield >= b.hp:
                if lost < b.hp:
                    total -= 500
                else:       # 挡不住了，全力打：血量是估的，打光了就能赢
                    left = sum(max(h, 0) for h in hps) / max(1, sum(e.hp for e in b.enemies))
                    total -= 5000 + 1000 * left
        return bonus + total / len(cases)

    def _walk(self, rest, mana, last, mult, buff, boar, shield, cases, bonus, played, path):
        self.nodes += 1
        score = self._final(shield, cases, bonus) - 0.01 * len(path)
        if score > self.top[0]:
            self.top = (score, path)
        if self.nodes > NODE_BUDGET or played >= self.start.limit:
            return
        seen = set()
        for i in rest:
            card = self.cards[i]
            key = (card.name, card.cost, card.free)
            cost = 0 if card.free else max(card.cost, 0)
            if key in seen or cost > mana:
                continue
            seen.add(key)
            nlast, nmult = chain(last, mult, card.cost)
            gain, nbuff, nboar, ncases = self._apply(card, nmult, buff, boar, cases)
            if card.fetch:          # 出牌名额快用完了，抽到也打不出去
                gain -= max(0, card.fetch * nmult - (self.start.limit - played - 1)) * FETCH_WORTH
            self._walk(tuple(j for j in rest if j != i), mana - cost + card.mana * nmult, nlast, nmult,
                       nbuff, nboar, shield + card.shield * nmult, ncases, bonus + gain,
                       played + 1, path + (i,))

    def _hit(self, card, damage, hps, stuns, order):
        """打一张攻击牌，返回 (收益, 新血量, 新定身概率)。"""
        gain, hps, stuns = 0.0, list(hps), list(stuns)
        alive = [i for i in order if hps[i] > 0]
        if not alive and self.start.behind:       # 打在刚补上来的敌人身上
            gain += min(damage * (1.6 if card.aoe else 1), 1500) * DAMAGE_WORTH * 0.9
        for i in alive if card.aoe else alive[:1]:
            gain += min(hps[i], damage) * DAMAGE_WORTH
            hps[i] -= damage
            if hps[i] <= 0:
                gain += KILL_WORTH
            if hps[i] > 0 and card.stun:
                stuns[i] = 1 - (1 - stuns[i]) * (1 - card.stun)
        return gain, tuple(hps), tuple(stuns)

    def _apply(self, card, mult, buff, boar, cases):
        b, gain = self.start, -card.hold
        if card.attack:
            damage = (card.aoe or card.single) * mult * (1 + buff / 100)
            results = [self._hit(card, damage, *case, order) for case, order in zip(cases, self.orders)]
            gain += sum(r[0] for r in results) / len(results)
            cases = tuple(r[1:] for r in results)
            if boar > 0:
                buff, boar = buff + 10, boar - 1
                gain += 1.5 * self.turns
        if card.buff:
            buff += card.buff * mult
            gain += card.buff * mult * BUFF_WORTH * self.turns
        if card.draw:
            gain += card.draw * mult * DRAW_WORTH * self.turns
        if card.fetch:                      # 抽到什么不知道；魔法用光了就没多大用，靠每张重算自然排前面
            gain += card.fetch * mult * FETCH_WORTH
        if card.heal:
            gain += min(card.heal * mult, max(0, b.max_hp - b.hp)) * HEAL_WORTH
        if card.coin:
            gain += card.coin * 0.8
        if card.summon:
            boar += 5
            gain += 3 * self.turns
        if not card.known:
            gain += 1
        return gain, buff, boar, cases


def next_round(now, turn, seen, ended, mana):
    """现在第几回合。now 是记着的，turn 是这次认到的（可能为 None），seen 是上次认到的。

    数字会认错（4 认成 8，10 认成 1），所以另外看：点过「结束回合」、魔法又回满，就是新回合。
    """
    cut = turn is not None and any(
        len(str(n)) > len(str(turn)) and str(n).startswith(str(turn)) for n in (now, now + 1))
    if turn is not None and turn != now and not cut \
            and (now == 0 or turn == now + 1 or turn == seen):
        return turn
    if ended and mana is not None and mana >= 3:
        return now + 1
    return now


# ---------- 选牌 ----------

# 用战斗模拟器量过：往牌组里加一张，看打完剩多少血、赢多少场
CARD_SCORE = {
    "幻音": 96, "泰山": 92, "高级防御": 86, "中级防御": 84, "龙葵": 82, "飞砂": 80, "熊熊烈火": 78,
    "冲撞": 62, "火焰": 60, "突进": 58, "防御": 57, "雷咒": 55, "辛香料": 54, "甘霖": 54, "火椒": 48,
    "恢复": 46, "龙鳞": 44, "碧水穿云": 42, "南明离火": 38, "贪婪": 36, "小贪婪": 30,
    "轰炸": 90, "冰冻": 75, "米糕": 56, "连诛": 61, "金创药": 50, "鉴宝镜": 25, "天香": 40, "黄芪": 45, "烤肉": 35, "无相": 20, "龙涎": 70, "龙珠": 55, "灵水": 52, "灵泉": 62, "玉露": 30, "金印": 25,
}


def score_card(card, deck, hp_rate):
    """升级、宝箱三选一时给一张牌打分。deck 是本关已拿过的牌名。"""
    score = CARD_SCORE.get(card.name)
    if score is None:
        # 没见过的牌按数值估：和同费用的已知牌大致对得上
        cost = max(card.cost, 0)
        score = 40 + card.single / 20 + card.aoe / 5.5 + card.shield / 5 + card.buff * 1.5 \
            + card.draw * 40 + card.mana * 8 + card.heal / 3 + card.stun * 15 - cost * 8
        score = min(score, 95) if cost <= 3 else 15     # 4 费以上基本打不出去
    same = sum(1 for n in deck if n == card.name)
    score -= same * (14 if card.cost >= 2 else 7)
    heavy = sum(1 for n in deck if n in CARDS and CARDS[n].cost >= 2)
    if card.cost >= 2:
        score -= heavy * 8          # 每回合只有 3 点魔法，高费牌多了会卡手
    if card.heal and hp_rate < 0.6:
        score += 30 * (1 - hp_rate)
    if card.shield and hp_rate < 0.4:
        score += 8
    return score


# 宝石：镶在一张牌上，每次打出那张牌都生效。改费用的会打乱连击，排最后
GEM_SCORE = (("抽", 90), ("伤害", 75), ("护盾", 70), ("气血|治疗|吸血", 60), ("消耗|魔法", 20))


def score_gem(text):
    return next((score for word, score in GEM_SCORE if re.search(word, text)), 45)


def pick_socket(cards, gem, deck, hp_rate):
    """宝石镶给哪张牌，返回下标。cards 是可以镶的牌。"""
    def value(card):
        score = score_card(card, [n for n in deck if n != card.name], hp_rate)
        if card.hold or card.summon:
            return score - 200                      # 一场只用一次
        if re.search("伤害|击杀|吸血", gem):
            return score + (100 if card.attack else 0)
        if "护盾" in gem:
            return score + (100 if card.shield else 0)
        return score + (100 if card.cost == 0 else 0)   # 抽牌之类：0 费牌每次都打得出去
    return max(range(len(cards)), key=lambda i: value(cards[i]))


def pick_card(cards, deck, hp_rate):
    """返回最该拿的下标。"""
    return max(range(len(cards)), key=lambda i: score_card(cards[i], deck, hp_rate))
