"""整数线性（不）等式组求解模板（cvxpy）

场景
    x1 ... x20 共 20 个整数变量，每条约束是若干 x 的线性组合与常数比较。
    系数可以是 +1 / -1 / 其它整数；关系可以是 =、>=、<=。
    另外每个 x 只能取 DOMAIN 里的值，这里是 {1, 2, 3}。

    写约束的三个入口：
        eq(左边, 常数)   ->  左边  =  常数
        ge(左边, 常数)   ->  左边 >=  常数
        le(左边, 常数)   ->  左边 <=  常数     （内部乘 -1，等价于 -左边 >= -常数）
    左边既可以是下标列表（系数全 +1），也可以是 add(...) 拼出来的系数字典：
        eq([1, 3, 6], 4)              ->  x1 + x3 + x6 = 4
        ge(add(1, (2, -1)), 0)        ->  x1 - x2 >= 0
        le([3, 4], 5)                 ->  x3 + x4 <= 5

数学模型
    A x  = b        （等式）
    G x >= h        （不等式；<= 统一乘 -1 转成 >=，所以内部只有两种 sense）

    这本质是可行性 / 约束满足问题，没有天然目标函数，所以
        min  0
        s.t. A x = b,  G x >= h,  x ∈ DOMAIN^n ∩ Z^n
    求解器（分支定界）必须有目标才能跑，min 0 的含义是「只找可行点」。
    解不唯一、又想让每次跑出同一组数，再换成 min Σx（见 OBJECTIVE）。

求解器
    整数规划不能用 OSQP / CLARABEL / SCS 这类连续锥求解器，必须用支持
    mixed-integer 的 solver。优先级见 SOLVER_PRIORITY：
      1. HIGHS    —— 开源 MIP 首选，稳、快、数值可靠（pip install highspy 后 cvxpy 即可调用）
      2. MOSEK    —— 商业授权，有 license 才可用
      3. ECOS_BB  —— cvxpy 自带的分支定界，只适合小规模玩具问题，数值上比较脆
    代码会自动挑一个「已安装 + 这次没报错」的求解器。
"""

from __future__ import annotations

import contextlib
import io
import os
import sys


@contextlib.contextmanager
def _quiet_c_stdout():
    """临时把 C 层 stdout（fd 1）重定向到 devnull。

    highspy 那三行 "Running HiGHS ... / Includes third-party software ..." 是 C++ 的
    std::cout 直接写到文件描述符 1 的，Python 层的 sys.stdout 重定向/contextlib 拦不住，
    只能动 fd。它并不是在 solve 时打印的，而是 import cvxpy 探测求解器时吐一次。
    """
    try:
        sys.stdout.flush()
        fd = sys.stdout.fileno()
    except (AttributeError, OSError, io.UnsupportedOperation):
        yield
        return
    saved = os.dup(fd)
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, fd)
        yield
    finally:
        sys.stdout.flush()
        os.dup2(saved, fd)
        os.close(devnull)
        os.close(saved)


with _quiet_c_stdout():  # 挡住 highspy 在 import 阶段输出的 banner
    import cvxpy as cp

import numpy as np

N = 27  # 变量个数：x1 ... x20
NAMES = [f"x{i}" for i in range(1, N + 1)]

# 每个变量的取值集合。连续整数区间（如 1,2,3）直接用上下界刻画，比 one-hot 快得多；
# 不连续（如 1,3,5）会自动改用 one-hot 编码。
DOMAIN = (1, 2, 3)

# 取值约束的写法：
#   "bound" —— x >= 1, x <= 3，求解器当原生变量上下界处理（默认，最快）
#   "norm"  —— ||x - 2||_∞ <= 1，同一个盒子的范数写法，会多一个辅助变量和几行不等式
# 两者描述的可行域完全一样（都是 conv{1,2,3}），只是交给求解器的形式不同。
DOMAIN_FORM = "bound"

# 目标函数：
#   "zero" —— min 0，纯可行性。方程组解唯一时这是唯一正确的写法（也不需要别的）
#   "sum"  —— min Σx，多解时用来挑一组「总和最小」的规范解，保证每次复现同一答案
OBJECTIVE = "zero"

# 求解器优先级：排在前面的先试
SOLVER_PRIORITY = ["HIGHS", "MOSEK", "ECOS_BB"]

# 内部只保留这两种 sense，<= 会被 le() 转成 >=
EQUAL, GREATER = "==", ">="
SYMBOL = {EQUAL: "=", GREATER: "≥"}


# --------------------------------------------------------------------------
# 1. 写约束
# --------------------------------------------------------------------------
def add(*items, coeff: int = 1) -> dict[int, int]:
    """构造一条约束的左边，系数可正可负。

    add(1, 2, 3)          ->  x1 + x2 + x3
    add(1, (2, -1), 3)    ->  x1 - x2 + x3        （用元组给单项指定系数）
    add(1, 2, coeff=-1)   ->  -x1 - x2            （coeff 是整体倍数）
    add((4, 3), (5, -2))  ->  3*x4 - 2*x5
    """
    left: dict[int, int] = {}
    for it in items:
        idx, c = (it, coeff) if isinstance(it, int) else (it[0], it[1] * coeff)
        left[idx] = left.get(idx, 0) + c
    return {k: v for k, v in left.items() if v}  # 去掉系数和为 0 的项


def negate(left: dict[int, int]) -> dict[int, int]:
    """整条约束乘 -1：系数与常数同时变号。"""
    return {k: -v for k, v in left.items()}


def _as_left(x) -> dict[int, int]:
    """把「下标列表 / 单个下标 / 已有字典」统一成系数字典。"""
    if isinstance(x, dict):
        return dict(x)
    if isinstance(x, (list, tuple, set)):
        return add(*x)
    return add(x)


def eq(left, rhs: int) -> tuple[dict[int, int], str, int]:
    """左边 = rhs。"""
    return (_as_left(left), EQUAL, rhs)


def ge(left, rhs: int) -> tuple[dict[int, int], str, int]:
    """左边 >= rhs。"""
    return (_as_left(left), GREATER, rhs)


def le(left, rhs: int) -> tuple[dict[int, int], str, int]:
    """左边 <= rhs。乘 -1 转成等价的大于等于：-左边 >= -rhs。"""
    return (negate(_as_left(left)), GREATER, -rhs)


def in_set(x, values=DOMAIN, form: str = DOMAIN_FORM) -> list:
    """约束 x 的每个分量只能取 values 里的值。

    form="bound"：连续整数区间用上下界（默认，求解器直接当变量 bounds，最快）
    form="norm" ：等价的无穷范数球写法 ||x - (lo+hi)/2||_inf <= (hi-lo)/2
    values 不连续（如 1,3,5）时，两种 form 都退化为 one-hot 布尔编码：
                  x = Σ v_k * b_k, 且 Σ b_k = 1

    注意：范数只能刻画凸集，{1,2,3}^n 不是凸集，所以范数约束给的是它的凸包 [1,3]^n，
    真正的「只取 1/2/3」必须靠 integer=True 提供。
    """
    vals = sorted(set(values))
    if vals == list(range(vals[0], vals[-1] + 1)):
        lo, hi = vals[0], vals[-1]
        if form == "norm":
            return [cp.norm_inf(x - (lo + hi) / 2) <= (hi - lo) / 2]
        if form == "bound":
            return [x >= lo, x <= hi]
        raise ValueError(f'form 只能是 "bound" 或 "norm"，收到 {form!r}')

    k, n = len(vals), x.shape[0]
    b = cp.Variable((k, n), boolean=True)
    return [cp.sum(b, axis=0) == 1, x == np.array(vals) @ b]


# --------------------------------------------------------------------------
# 2. 组装 A x = b 和 G x >= h
# --------------------------------------------------------------------------
def build_system(constraints, n: int = N):
    """把 [eq/ge/le 生成的 (系数字典, sense, 常数), ...] 拆成两组矩阵。

    返回 (A, b, G, h)：等式部分是 A x = b，不等式部分是 G x >= h。
    没有对应约束时返回 0 行的空矩阵，后续可以直接跳过。
    """
    eq_rows, eq_rhs, ge_rows, ge_rhs = [], [], [], []
    for r, item in enumerate(constraints, 1):
        if len(item) != 3:
            raise ValueError(f"第 {r} 条约束格式不对，请用 eq()/ge()/le() 生成")
        left, sense, rhs = item
        row = np.zeros(n, dtype=np.int64)
        for idx, c in left.items():
            if not 1 <= idx <= n:
                raise ValueError(f"第 {r} 条约束里的 x{idx} 超出范围 1..{n}")
            row[idx - 1] += c
        if sense == EQUAL:
            eq_rows.append(row)
            eq_rhs.append(rhs)
        elif sense == GREATER:
            ge_rows.append(row)
            ge_rhs.append(rhs)
        else:
            raise ValueError(f"第 {r} 条约束的 sense 只能是 '==' 或 '>='，收到 {sense!r}")

    A = np.array(eq_rows, dtype=np.int64).reshape(-1, n)
    b = np.array(eq_rhs, dtype=np.int64)
    G = np.array(ge_rows, dtype=np.int64).reshape(-1, n)
    h = np.array(ge_rhs, dtype=np.int64)
    return A, b, G, h


def _cvx_constraints(constraints, x, n: int = N, values=DOMAIN, form: str = DOMAIN_FORM) -> list:
    """把约束列表翻译成 cvxpy 的约束对象（等式 + 不等式 + 取值域）。"""
    A, b, G, h = build_system(constraints, n)
    cons = []
    if A.shape[0]:
        cons.append(A @ x == b)
    if G.shape[0]:
        cons.append(G @ x >= h)
    if values is not None:
        cons += in_set(x, values, form=form)
    return cons


# --------------------------------------------------------------------------
# 3. 求解
# --------------------------------------------------------------------------
def _run(prob: cp.Problem, verbose: bool = False) -> tuple[str, str]:
    """按 SOLVER_PRIORITY 挑一个能用的求解器跑，返回 (求解器名, 状态)。"""
    installed = set(cp.installed_solvers())
    errors = []
    for name in SOLVER_PRIORITY:
        if name not in installed:
            continue
        opts = {"output_flag": False} if name == "HIGHS" and not verbose else {}
        ctx = contextlib.nullcontext() if verbose else _quiet_c_stdout()
        try:
            with ctx:  # 兜底：个别版本首次建 Highs 对象时也会再吐一次 banner
                prob.solve(solver=name, verbose=verbose, **opts)
        except Exception as e:  # 缺授权 / 数值失败 / 不支持的建模方式
            errors.append(f"{name}: {e}")
            continue
        if prob.status in (None, cp.SOLVER_ERROR):
            errors.append(f"{name}: {prob.status}")
            continue
        return name, prob.status
    raise RuntimeError("没有可用的整数求解器，先 pip install highspy\n" + "\n".join(errors))


def solve(
        constraints,
        n: int = N,
        values=DOMAIN,
        objective: str = OBJECTIVE,
        form: str = DOMAIN_FORM,
        verbose: bool = False,
) -> list[int] | None:
    """求解带取值约束的整数线性（不）等式组。

    constraints : [eq(...)/ge(...)/le(...), ...]
    values      : 每个变量的允许取值集合，默认 DOMAIN = {1, 2, 3}；传 None 表示只要求整数不限范围
    objective   : "zero"（min 0，纯可行性，默认）/ "sum"（min Σx，多解时挑规范解）
    form        : 取值约束写成 "bound"（上下界）还是 "norm"（∞-范数球）
    返回: n 个整数（按 x1..xn 顺序）；无解返回 None。
    """
    x = cp.Variable(n, integer=True)
    cons = _cvx_constraints(constraints, x, n, values, form)

    objective = (objective or "zero").lower()
    if objective == "sum":
        prob = cp.Problem(cp.Minimize(cp.sum(x)), cons)
    elif objective == "zero":
        prob = cp.Problem(cp.Minimize(0), cons)
    else:
        raise ValueError(f'objective 只能是 "zero" 或 "sum"，收到 {objective!r}')

    name, status = _run(prob, verbose)
    print(f"[solver={name}] 状态={status}")
    if status in (cp.OPTIMAL, cp.OPTIMAL_INACCURATE):
        return [int(round(v)) for v in x.value]
    if status in (cp.INFEASIBLE, cp.INFEASIBLE_INACCURATE):
        print("这组约束无解")
    return None


# --------------------------------------------------------------------------
# 4. 校验
# --------------------------------------------------------------------------
def verify(constraints, sol, n: int = N, values=DOMAIN) -> bool:
    """把解代回每条约束逐条检查（等式要求相等，不等式要求 >=），再检查取值域。"""
    ok = True
    for r, (left, sense, rhs) in enumerate(constraints, 1):
        total = sum(c * sol[i - 1] for i, c in left.items())
        good = total == rhs if sense == EQUAL else total >= rhs
        if not good:
            ok = False
        terms = " + ".join(
            (f"x{i}" if c == 1 else (f"-x{i}" if c == -1 else f"{c}*x{i}"))
            for i, c in left.items()
        ).replace("+ -", "- ")
        print(f"  [{'OK ' if good else 'FAIL'}] 约束{r:>2}: {terms} = {total:<4} "
              f"(要求 {SYMBOL[sense]} {rhs})")

    if values is not None:
        allowed = tuple(sorted(set(values)))
        bad = [f"x{i}={v}" for i, v in enumerate(sol, 1) if v not in allowed]
        if bad:
            print(f"  [FAIL] 取值检查: {' '.join(bad)} 不在 {allowed} 内")
            ok = False
        else:
            print(f"  [OK ] 取值检查: 全部属于 {allowed}")
    return ok


def show(sol) -> None:
    pairs = [(NAMES[i - 1] if i <= len(NAMES) else f"x{i}", v) for i, v in enumerate(sol, 1)]
    print("  解: " + ", ".join(f"{name}={v}" for name, v in pairs))
    print("  字典: " + str(dict(pairs)))


# --------------------------------------------------------------------------
# 5. 解集分析：解到底唯一不唯一
# --------------------------------------------------------------------------
def ranges(constraints, n: int = N, values=DOMAIN, verbose: bool = True) -> tuple[list, bool]:
    """逐个变量求它在可行域里的最小值/最大值。

    对每个变量单独做一次 min 和一次 max（共 2n 次小问题，很快）：
      min == max  ->  该变量被约束唯一确定
      min <  max  ->  它可以在区间里浮动，解不唯一
    """
    out = []
    for j in range(n):
        x = cp.Variable(n, integer=True)
        p = cp.Problem(cp.Minimize(x[j]), _cvx_constraints(constraints, x, n, values))
        _run(p)
        lo = int(round(p.value)) if p.value is not None else None

        y = cp.Variable(n, integer=True)
        q = cp.Problem(cp.Maximize(y[j]), _cvx_constraints(constraints, y, n, values))
        _run(q)
        hi = int(round(q.value)) if q.value is not None else None
        out.append((lo, hi))

    fixed = sum(1 for lo, hi in out if lo is not None and lo == hi)
    if verbose:
        for j, (lo, hi) in enumerate(out, 1):
            tag = "唯一" if lo == hi else (f"浮动 [{lo}, {hi}]" if lo is not None else "不可行")
            print(f"  x{j:<3} {tag}")
    unique = fixed == n
    print(f"  {n} 个变量中 {fixed} 个被唯一确定" + ("，解唯一" if unique else f"，{n - fixed} 个有浮动"))
    return out, unique


# --------------------------------------------------------------------------
# 6. 无解诊断（约束/常数写错时用）
# --------------------------------------------------------------------------
def diagnose(constraints, n: int = N, values=DOMAIN) -> list[tuple[int, int]]:
    """允许每条约束带 ± 违约量，最小化总违约，从而定位是哪几条在打架。

    数学上就是 min ||残差||_1，用松弛变量线性化：
      等式  ： A x - b = over - under          ，代价 over + under
      不等式： G x - h >= -short               ，代价 short（只罚没满足的部分）
    返回 [(约束序号, 偏差), ...]，等式偏差 > 0 表示算出来比常数大。
    """
    A, b, G, h = build_system(constraints, n)
    me, mg = A.shape[0], G.shape[0]
    x = cp.Variable(n, integer=True)
    cons, cost = [], 0
    if me:
        over, under = cp.Variable(me, nonneg=True), cp.Variable(me, nonneg=True)
        cons.append(A @ x - b == over - under)
        cost = cost + cp.sum(over) + cp.sum(under)
    if mg:
        short = cp.Variable(mg, nonneg=True)
        cons.append(G @ x - h >= -short)
        cost = cost + cp.sum(short)
    if values is not None:
        cons += in_set(x, values)

    prob = cp.Problem(cp.Minimize(cost), cons)
    name, status = _run(prob)
    if status not in (cp.OPTIMAL, cp.OPTIMAL_INACCURATE):
        print(f"  [solver={name}] 诊断失败: {status}")
        return []

    sol = [int(round(v)) for v in x.value]
    print(f"  最小违约总量 = {prob.value:.0f}，最接近可行的解:")
    print("  " + ", ".join(f"x{i}={v}" for i, v in enumerate(sol, 1)))

    bad = []
    for r, (left, sense, rhs) in enumerate(constraints, 1):
        total = sum(c * sol[k - 1] for k, c in left.items())
        if (sense == EQUAL and total != rhs) or (sense == GREATER and total < rhs):
            bad.append((r, total - rhs))
            terms = " ".join(
                (f"+ x{k}" if c == 1 else (f"- x{k}" if c == -1 else f"+ {c}x{k}"))
                for k, c in left.items()
            ).lstrip("+ ")
            print(f"  [冲突] 约束{r:<2}: {terms} = {total}, 期望 {SYMBOL[sense]} {rhs}, "
                  f"差 {total - rhs:+d}")
    return bad


def suggest_fix(constraints, n: int = N, values=DOMAIN, window: int = 6) -> tuple[int, int] | None:
    """逐条微调右端常数，找出能让整个系统变可行的最小改动（±window 内）。"""
    for i, (left, sense, rhs) in enumerate(constraints):
        for d in sorted(range(-window, window + 1), key=abs):
            if d == 0:
                continue
            trial = list(constraints)
            trial[i] = (left, sense, rhs + d)
            with contextlib.redirect_stdout(io.StringIO()):
                fixed = solve(trial, n=n, values=values) is not None
            if fixed:
                print(f"  把第 {i + 1} 条常数 {rhs} 改成 {rhs + d} (Δ{d:+d}) 后全系统可行")
                return i + 1, rhs + d
    print(f"  单条常数 ±{window} 内怎么改都不可行，可能是变量下标写错或不止一处笔误")
    return None


# --------------------------------------------------------------------------
# 7. 在这里写你的约束
# --------------------------------------------------------------------------
# 等式 eq(左边, 常数)、大于等于 ge(左边, 常数)、小于等于 le(左边, 常数)。
# 左边 = 下标列表（系数全 +1）或 add(...)（自定义系数，可负）。
#
#   eq([1, 3, 6], 4)             x1 + x3 + x6 = 4
#   eq(add(1, (2, -1)), 3)       x1 - x2 = 3
#   ge(add(1, (2, -1)), 0)       x1 - x2 >= 0
#   le([3, 4], 5)                x3 + x4 <= 5      （内部变成 -x3 - x4 >= -5）
CONSTRAINTS = [
    eq([7, 13], 5),
    eq([9, 14], 5),
    eq([1, 2, 3, 4], 10),
    eq([10, 15], 4),
    eq([11, 5, 6, 4, 7, 8, 23], 16),
    eq([12, 1, 17, 3], 10),
    eq([7, 8, 13, 14, 3, 4, 15, 5, 6, 1], 24),
    eq([3, 23, 27], 8),
    eq([19, 20, 5, 21, 2, 22, 23], 14),
    eq([8, 24, 3, 4, 25, 26, 27], 16),
    eq([2, 26], 4),
    eq([21, 25], 5),
    eq([3, 4, 5], 6),
    eq([24, 20, 5, 6, 6, 7, 8], 15),
    eq([8, 20], 4),
    eq([5, 6, 19], 5),
    eq([18, 6, 13, 9], 8),
    eq([7, 7, 8, 16], 11),
    eq([16, 18, 19, 8], 9),
    eq([6, 16], 5),
    eq([5, 6, 18], 5),
    eq([5, 24], 4),
    eq([3, 4, 21], 8),
    eq([2, 25], 4),
    eq([3, 7, 8], 8),
    eq([4, 17], 5),
]

if __name__ == "__main__":
    # 每个 xi ∈ {1, 2, 3}，目标 min 0（纯可行性；解唯一时这就够了）
    solution = solve(CONSTRAINTS)
    # 多解想固定一组规范答案：solve(CONSTRAINTS, objective="sum")
    # 只要求非负整数（不限范围）：solve(CONSTRAINTS, values=None)
    # 0/1 变量：solve(CONSTRAINTS, values=(0, 1))
    if solution is None:
        print("\n诊断:")
        diagnose(CONSTRAINTS)
        print("\n尝试单条修正:")
        suggest_fix(CONSTRAINTS)
        raise SystemExit(1)
    show(solution)
    print(f"  校验: {'全部满足' if verify(CONSTRAINTS, solution) else '存在不满足项'}")
    print("\n解集分析:")
    ranges(CONSTRAINTS, verbose=False)
