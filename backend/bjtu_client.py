from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urlencode

import httpx
from bs4 import BeautifulSoup

from .models import BJTU_REMAINS_BASE_URL, BJTU_SELECT_URL, CourseRecord


class AuthExpiredError(Exception):
    """Raised when BJTU session cookie is missing, invalid, or redirected to CAS login."""


class BjtuRequestError(Exception):
    """Raised on network or HTTP error while querying aa.bjtu.edu.cn."""


DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": BJTU_REMAINS_BASE_URL,
}


def build_remains_url(
    kch: str = "",
    jsh: str = "",
    college: str = "",
    skxq: str = "",
    skjc: str = "",
    is_ug_task: str = "",
    page: Optional[int] = None,
) -> str:
    params = {
        "college": college,
        "skxq": skxq,
        "skjc": skjc,
        "is_ug_task": is_ug_task,
        "jsh": jsh,
        "kch": kch,
        "has_advance_query": "",
    }
    if page and page > 1:
        params["page"] = str(page)
    return f"{BJTU_REMAINS_BASE_URL}?{urlencode(params)}"


def extract_cookie_from_input(raw: str) -> str:
    """
    Accepts either:
    1) A plain cookie string: `sessionid=abc; csrftoken=xyz`
    2) A `Cookie: ...` header line
    3) A full `Copy as cURL` command copied from Chrome DevTools Network tab
    """
    text = raw.strip()
    if not text:
        return ""

    # Match cURL -b '...' / --cookie '...' / -H 'Cookie: ...'
    curl_patterns = [
        r"(?:-b|--cookie)\s+['\"]([^'\"]+)['\"]",
        r"-H\s+['\"]cookie:\s*([^'\"]+)['\"]",
        r"-H\s+['\"]Cookie:\s*([^'\"]+)['\"]",
    ]
    for pat in curl_patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            return m.group(1).strip()

    # Strip leading "Cookie:" if pasted directly as a header
    if text.lower().startswith("cookie:"):
        return text.split(":", 1)[1].strip()

    return text


def parse_course_title(raw_title: str) -> tuple[str, str, str, str, str]:
    """
    Parses BJTU 课堂 cell text, e.g.:
      '[本] C211004B 视频媒体创意设计 01 建设学院'
      '[本] M102001B 高等数学A(一) 03 数学与统计学院'
    Returns: (course_tag, course_code, course_name, class_no, college)
    """
    cleaned = " ".join(raw_title.split())
    course_tag = ""
    rest = cleaned

    tag_match = re.match(r"^(\[[^\]]+\])\s*(.*)$", rest)
    if tag_match:
        course_tag = tag_match.group(1)
        rest = tag_match.group(2).strip()

    tokens = rest.split()
    if not tokens:
        return course_tag, "", cleaned, "", ""

    course_code = ""
    idx = 0
    # Course code usually looks like C211004B, M102001B, B101001B, etc. (letters+digits)
    if re.match(r"^[A-Za-z0-9_-]{4,16}$", tokens[0]) and any(c.isdigit() for c in tokens[0]):
        course_code = tokens[0]
        idx = 1

    remaining = tokens[idx:]
    class_no = ""
    college = ""
    course_name = ""

    # Look for a 2-digit or 1-3 digit class_no token (like '01', '02', '12')
    class_idx = -1
    for i in range(len(remaining) - 1, -1, -1):
        if re.match(r"^\d{1,3}$", remaining[i]):
            class_idx = i
            break

    if class_idx != -1:
        course_name = " ".join(remaining[:class_idx]).strip()
        class_no = remaining[class_idx]
        college = " ".join(remaining[class_idx + 1 :]).strip()
    else:
        course_name = " ".join(remaining).strip()

    return course_tag, course_code, course_name, class_no, college


def _safe_int(val: str) -> int:
    m = re.search(r"-?\d+", val.replace(",", ""))
    return int(m.group(0)) if m else 0


def parse_remains_html(html: str, query_kch: str = "") -> list[CourseRecord]:
    """
    Parses the HTML table returned by aa.bjtu.edu.cn/course_selection/courseselecttask/remains/
    Uses header-name matching with positional fallbacks matching the BJTU page layout.
    """
    soup = BeautifulSoup(html, "html.parser")

    # Detect CAS / login page
    title_text = (soup.title.string or "") if soup.title else ""
    body_text = soup.get_text(" ", strip=True)
    if (
        "统一身份认证" in title_text
        or "统一身份认证" in body_text[:400]
        or soup.find("input", {"name": "password"}) is not None
        or ("登录" in title_text and "教学支撑平台" not in title_text)
    ):
        raise AuthExpiredError("教务系统登录态已失效，请重新粘贴 Cookie。")

    # Find the course table (look for a table containing '本科生' and '课余量')
    target_table = None
    for table in soup.find_all("table"):
        text = table.get_text(" ", strip=True)
        if "本科生" in text and "课余量" in text:
            target_table = table
            break

    if target_table is None:
        # Possibly valid page with 0 results
        if "课堂课余量查询" in body_text or "教学支撑平台" in body_text:
            return []
        raise AuthExpiredError("未识别到教务系统课余量表格，可能登录已过期或页面结构异常。")

    rows = target_table.find_all("tr")
    if len(rows) < 2:
        return []

    # Map header columns dynamically
    header_cells = rows[0].find_all(["th", "td"])
    headers = ["".join(c.get_text().split()) for c in header_cells]

    def find_col(keywords: list[str], fallback: int) -> int:
        for i, h in enumerate(headers):
            if all(k in h for k in keywords):
                return i
        return fallback

    col_seq = find_col(["序号"], 0)
    col_title = find_col(["课堂"], 1)
    col_ug_cap = find_col(["本科生", "容量"], 2)
    col_ug_rem = find_col(["本科生", "余量"], 3)
    col_pg_cap = find_col(["研究生", "容量"], 4)
    col_pg_rem = find_col(["研究生", "余量"], 5)
    col_restrict = find_col(["限选"], 6)
    col_credits = find_col(["学分"], 7)
    col_exam = find_col(["考试"], 8)
    col_teacher = find_col(["教师"], 9)
    col_schedule = find_col(["时间"], 10)

    records: list[CourseRecord] = []
    for row in rows[1:]:
        cells = row.find_all("td")
        if len(cells) < 4:
            continue

        def cell_text(idx: int) -> str:
            if 0 <= idx < len(cells):
                return " ".join(cells[idx].get_text(" ", strip=True).split())
            return ""

        raw_title = cell_text(col_title)
        if not raw_title or "没有找到" in raw_title or "暂无" in raw_title:
            continue

        tag, code, name, class_no, college = parse_course_title(raw_title)
        search_key = code or query_kch or name

        records.append(
            CourseRecord(
                seq=cell_text(col_seq),
                raw_title=raw_title,
                course_tag=tag,
                course_code=code,
                course_name=name,
                class_no=class_no,
                college=college,
                ug_capacity=_safe_int(cell_text(col_ug_cap)),
                ug_remains=_safe_int(cell_text(col_ug_rem)),
                pg_capacity=_safe_int(cell_text(col_pg_cap)),
                pg_remains=_safe_int(cell_text(col_pg_rem)),
                restriction=cell_text(col_restrict),
                hours_credits=cell_text(col_credits),
                exam_type=cell_text(col_exam),
                teacher=cell_text(col_teacher),
                schedule=cell_text(col_schedule),
                remains_url=build_remains_url(kch=search_key),
            )
        )

    return records


def parse_selects_title(raw_title: str) -> tuple[str, str, str, str]:
    """
    Parses BJTU selects/ page title text, e.g.:
      'C312018B:口译 01 语传学院'
      'C211004B:视频媒体创意设计 01 建设学院'
    Returns: (course_code, course_name, class_no, college)
    """
    cleaned = " ".join(raw_title.split())
    course_code = ""
    rest = cleaned
    if ":" in cleaned or "：" in cleaned:
        parts = re.split(r"[:：]", cleaned, maxsplit=1)
        if re.match(r"^[A-Za-z0-9_-]{4,16}$", parts[0].strip()):
            course_code = parts[0].strip().upper()
            rest = parts[1].strip()

    tokens = rest.split()
    class_no = ""
    college = ""
    course_name = rest
    class_idx = -1
    for i in range(len(tokens) - 1, -1, -1):
        if re.match(r"^\d{1,3}$", tokens[i]):
            class_idx = i
            break
    if class_idx != -1:
        course_name = " ".join(tokens[:class_idx]).strip()
        class_no = tokens[class_idx]
        college = " ".join(tokens[class_idx + 1 :]).strip()
    return course_code, course_name, class_no, college


def parse_selects_html(html: str) -> list[CourseRecord]:
    """
    Parses https://aa.bjtu.edu.cn/course_selection/courseselecttask/selects/
    Detects whether each course row has an enabled checkbox (空框可选状态) vs '无余量'.
    """
    soup = BeautifulSoup(html, "html.parser")
    title_text = (soup.title.string or "") if soup.title else ""
    body_text = soup.get_text(" ", strip=True)
    if (
        "统一身份认证" in title_text
        or "统一身份认证" in body_text[:400]
        or soup.find("input", {"name": "password"}) is not None
    ):
        raise AuthExpiredError("教务系统登录态已失效，请重新粘贴 Cookie。")

    records: list[CourseRecord] = []
    for row in soup.find_all("tr"):
        cells = row.find_all("td")
        if len(cells) < 4:
            continue

        first_cell = cells[0]
        title_cell_text = " ".join(cells[1].get_text(" ", strip=True).split())
        if not title_cell_text or (":" not in title_cell_text and "：" not in title_cell_text):
            continue

        code, name, class_no, college = parse_selects_title(title_cell_text)
        if not code:
            continue

        cb = first_cell.find("input", {"type": "checkbox"})
        is_checkbox_available = cb is not None and not cb.has_attr("disabled")
        remains_num = _safe_int(cells[2].get_text(" ", strip=True))
        # If checkbox is selectable but number cell wasn't parsed >0, treat as at least 1
        effective_remains = remains_num if remains_num > 0 else (1 if is_checkbox_available else 0)
        if not is_checkbox_available and "无余量" in first_cell.get_text():
            effective_remains = 0

        credits = " ".join(cells[3].get_text(" ", strip=True).split()) if len(cells) > 3 else ""
        restriction = " ".join(cells[4].get_text(" ", strip=True).split()) if len(cells) > 4 else ""
        exam_type = " ".join(cells[5].get_text(" ", strip=True).split()) if len(cells) > 5 else ""
        teacher = " ".join(cells[6].get_text(" ", strip=True).split()) if len(cells) > 6 else ""
        schedule = " ".join(cells[7].get_text(" ", strip=True).split()) if len(cells) > 7 else ""

        records.append(
            CourseRecord(
                raw_title=title_cell_text,
                course_tag="[选课页]",
                course_code=code,
                course_name=name,
                class_no=class_no,
                college=college,
                ug_capacity=max(effective_remains, 0),
                ug_remains=effective_remains,
                restriction=restriction,
                hours_credits=credits,
                exam_type=exam_type,
                teacher=teacher,
                schedule=schedule,
                remains_url=BJTU_SELECT_URL,
            )
        )

    return records


# ---- Demo / Mock catalog for testing without live BJTU cookie ----
_DEMO_COURSES: list[dict] = [
    {
        "seq": "1",
        "course_tag": "[本]",
        "course_code": "C211004B",
        "course_name": "视频媒体创意设计",
        "class_no": "01",
        "college": "建设学院",
        "ug_capacity": 100,
        "ug_remains": 0,
        "pg_capacity": 2,
        "pg_remains": 2,
        "restriction": "混合课堂，请确认培养方案",
        "hours_credits": "32.0 / 2.0",
        "exam_type": "考查",
        "teacher": "易雨潇,史清源",
        "schedule": "第01-11周 星期四 第6节 海淀西校区,思源楼",
    },
    {
        "seq": "2",
        "course_tag": "[本]",
        "course_code": "C211004B",
        "course_name": "视频媒体创意设计",
        "class_no": "02",
        "college": "建设学院",
        "ug_capacity": 80,
        "ug_remains": 0,
        "pg_capacity": 0,
        "pg_remains": 0,
        "restriction": "无",
        "hours_credits": "32.0 / 2.0",
        "exam_type": "考查",
        "teacher": "史清源",
        "schedule": "第01-11周 星期二 第5节 海淀西校区,思源楼",
    },
    {
        "seq": "3",
        "course_tag": "[本]",
        "course_code": "M103012B",
        "course_name": "机器学习导论",
        "class_no": "01",
        "college": "计算机学院",
        "ug_capacity": 120,
        "ug_remains": 0,
        "pg_capacity": 10,
        "pg_remains": 3,
        "restriction": "限本科生",
        "hours_credits": "48.0 / 3.0",
        "exam_type": "考试",
        "teacher": "张伟",
        "schedule": "第01-16周 星期三 第3-4节 逸夫教学楼",
    },
    {
        "seq": "4",
        "course_tag": "[本]",
        "course_code": "G402008B",
        "course_name": "电影艺术赏析",
        "class_no": "01",
        "college": "语言与传播学院",
        "ug_capacity": 150,
        "ug_remains": 0,
        "pg_capacity": 0,
        "pg_remains": 0,
        "restriction": "通识选修",
        "hours_credits": "32.0 / 2.0",
        "exam_type": "考查",
        "teacher": "李明",
        "schedule": "第01-16周 星期五 第6节 思源西楼",
    },
    {
        "seq": "5",
        "course_tag": "[本]",
        "course_code": "S301015B",
        "course_name": "羽毛球(高级)",
        "class_no": "04",
        "college": "体育部",
        "ug_capacity": 35,
        "ug_remains": 0,
        "pg_capacity": 0,
        "pg_remains": 0,
        "restriction": "限本科生体育专项",
        "hours_credits": "32.0 / 1.0",
        "exam_type": "考查",
        "teacher": "王强",
        "schedule": "第01-16周 星期一 第4节 综合体育馆",
    },
]


class BjtuClient:
    def __init__(self) -> None:
        self._demo_overrides: dict[str, int] = {}

    def set_demo_remains(self, course_code: str, class_no: str, remains: int) -> None:
        key = f"{course_code.upper()}::{class_no}"
        self._demo_overrides[key] = max(0, remains)

    def clear_demo_overrides(self) -> None:
        self._demo_overrides.clear()

    def _query_demo(self, kch: str = "", jsh: str = "") -> list[CourseRecord]:
        k = kch.strip().lower()
        t = jsh.strip().lower()
        results: list[CourseRecord] = []
        for item in _DEMO_COURSES:
            code_l = item["course_code"].lower()
            name_l = item["course_name"].lower()
            teacher_l = item["teacher"].lower()
            if k and (k not in code_l and k not in name_l):
                continue
            if t and t not in teacher_l:
                continue
            key = f"{item['course_code'].upper()}::{item['class_no']}"
            ug_rem = self._demo_overrides.get(key, item["ug_remains"])
            raw_title = (
                f"{item['course_tag']} {item['course_code']} "
                f"{item['course_name']} {item['class_no']} {item['college']}"
            )
            results.append(
                CourseRecord(
                    **{
                        **item,
                        "raw_title": raw_title,
                        "ug_remains": ug_rem,
                        "remains_url": build_remains_url(kch=item["course_code"]),
                    }
                )
            )
        return results

    async def query_remains(
        self,
        cookie: str,
        kch: str = "",
        jsh: str = "",
        demo_mode: bool = False,
    ) -> list[CourseRecord]:
        if demo_mode:
            return self._query_demo(kch=kch, jsh=jsh)

        clean_cookie = extract_cookie_from_input(cookie)
        if not clean_cookie:
            raise AuthExpiredError("尚未配置教务系统 Cookie，请先在右上角「设置」中填入 Cookie。")

        url = build_remains_url(kch=kch.strip(), jsh=jsh.strip())
        headers = {**DEFAULT_HEADERS, "Cookie": clean_cookie}

        try:
            async with httpx.AsyncClient(
                timeout=15.0, follow_redirects=True
            ) as client:
                resp = await client.get(url, headers=headers)
        except httpx.RequestError as exc:
            raise BjtuRequestError(f"请求教务系统网络失败: {exc}") from exc

        final_url = str(resp.url)
        if "cas.bjtu.edu.cn" in final_url or "/login" in final_url:
            raise AuthExpiredError("教务系统 Cookie 已失效（已跳转至统一身份认证）。")

        if resp.status_code >= 400:
            raise BjtuRequestError(f"教务系统返回 HTTP {resp.status_code}")

        return parse_remains_html(resp.text, query_kch=kch.strip())

    async def query_selects(self, cookie: str) -> list[CourseRecord]:
        clean_cookie = extract_cookie_from_input(cookie)
        if not clean_cookie:
            raise AuthExpiredError("尚未配置教务系统 Cookie，请先在右上角「设置」中填入 Cookie。")

        headers = {**DEFAULT_HEADERS, "Cookie": clean_cookie, "Referer": BJTU_SELECT_URL}
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                resp = await client.get(BJTU_SELECT_URL, headers=headers)
        except httpx.RequestError as exc:
            raise BjtuRequestError(f"请求网上选课页失败: {exc}") from exc

        final_url = str(resp.url)
        if "cas.bjtu.edu.cn" in final_url or "/login" in final_url:
            raise AuthExpiredError("教务系统 Cookie 已失效（已跳转至统一身份认证）。")
        if resp.status_code >= 400:
            raise BjtuRequestError(f"网上选课页返回 HTTP {resp.status_code}")

        return parse_selects_html(resp.text)

    async def verify_cookie(self, cookie: str) -> tuple[bool, str]:
        try:
            records = await self.query_remains(cookie=cookie, kch="C211004B", demo_mode=False)
            return True, f"Cookie 有效！已成功连接教务系统（测试查询返回 {len(records)} 条记录）。"
        except AuthExpiredError as exc:
            return False, str(exc)
        except BjtuRequestError as exc:
            return False, str(exc)
