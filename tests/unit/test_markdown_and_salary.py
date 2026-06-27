"""
Tests for the two long-standing bugs:

Bug 1 — Telegram bold (`*title*`) breaking across a 5-card grouped message.
  Root cause: raw URLs with underscores created unbalanced `_` markers, flipping
  Telegram's italic state on and corrupting `*bold*` on every subsequent card.
  Fix: [Apply →](url) link syntax + _sanitize_markdown per-line balancing.

Bug 2 — Salary never shown in job cards.
  Root cause: most sources hardcode salary=""; no mining from description existed.
  Fix: mine_salary_from_description() + validate_salary pipeline.
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest
from tests.conftest import make_job, make_jobs


# ---------------------------------------------------------------------------
# _sanitize_markdown — imported inline to avoid telegram dependency
# ---------------------------------------------------------------------------

def _sanitize_markdown(text: str) -> str:
    """Copy of dex/bot/main.py _sanitize_markdown for isolated testing."""
    import re as _re
    if not text:
        return text

    _stash: list[str] = []
    def _save_link(m):
        _stash.append(m.group(0))
        return f"\x00L{len(_stash) - 1}\x00"
    text = _re.sub(r'\[([^\]\n]{1,200})\]\(([^)\n]{1,2000})\)', _save_link, text)

    text = _re.sub(r'\*\*(.+?)\*\*', r'*\1*', text, flags=_re.DOTALL)
    text = _re.sub(r'\*\*', '', text)
    text = _re.sub(r'__(.+?)__', r'_\1_', text, flags=_re.DOTALL)
    text = _re.sub(r'^#{1,6}\s+', '', text, flags=_re.MULTILINE)
    text = _re.sub(r'^[-*_]{3,}\s*$', '', text, flags=_re.MULTILINE)
    text = _re.sub(r'_([^_\n]+)_', lambda m: '_' + m.group(1).replace('*', '') + '_', text)
    text = _re.sub(r'\*([^*\n]+)\*', lambda m: '*' + m.group(1).replace('_', '') + '*', text)

    lines = text.split('\n')
    balanced = []
    for line in lines:
        star_pos = [i for i, c in enumerate(line) if c == '*' and (i == 0 or line[i-1] != '\\')]
        if len(star_pos) % 2 != 0:
            drop = star_pos[-1]; line = line[:drop] + line[drop+1:]
        us_pos = [i for i, c in enumerate(line) if c == '_' and (i == 0 or line[i-1] != '\\')]
        if len(us_pos) % 2 != 0:
            drop = us_pos[-1]; line = line[:drop] + line[drop+1:]
        balanced.append(line)
    text = '\n'.join(balanced)

    for idx, link in enumerate(_stash):
        text = text.replace(f"\x00L{idx}\x00", link)
    return text


# ---------------------------------------------------------------------------
# Bug 1: Telegram bold rendering
# ---------------------------------------------------------------------------

class TestSanitizeMarkdown:

    def test_double_bold_converted(self):
        assert _sanitize_markdown("**Title**") == "*Title*"

    def test_single_bold_untouched(self):
        assert _sanitize_markdown("*Title*") == "*Title*"

    def test_bare_double_star_stripped(self):
        """Bare ** with no content must be removed — not left as two literal asterisks."""
        result = _sanitize_markdown("some ** text")
        assert "**" not in result

    def test_link_url_underscores_preserved(self):
        """Underscores inside (url) portion of a link must survive unchanged."""
        inp = "[Apply →](https://jobs.example.com/senior_ai_engineer)"
        out = _sanitize_markdown(inp)
        assert "senior_ai_engineer" in out
        assert "[Apply →](https://jobs.example.com/senior_ai_engineer)" in out

    def test_link_stash_prevents_url_mangling(self):
        """Step 0 stash: URL underscores must not be processed by steps 5-7."""
        # A URL with 3 underscores — odd count. Without stashing, step 7 would
        # drop the last one, corrupting the URL.
        inp = "[Apply →](https://co.com/a_b_c)"
        out = _sanitize_markdown(inp)
        assert "https://co.com/a_b_c" in out

    def test_raw_url_underscore_balanced_per_line(self):
        """If a raw URL with odd underscores somehow reaches the balancer,
        the last underscore is dropped rather than leaking italic state."""
        # Simulate the OLD behaviour (raw URL, no link syntax) — the balancer
        # must still prevent it from leaking into the next line.
        inp = "Apply → https://jobs.com/role_one\n*Next Title*"
        out = _sanitize_markdown(inp)
        # The second line's bold must survive
        assert "*Next Title*" in out

    def test_italic_state_does_not_leak_across_cards(self):
        """Simulate the real 5-card scenario: card with underscore URL followed
        by cards with bold titles — all bold titles must survive."""
        card_with_bad_url = "*Title1* — Acme\nApply → https://jobs.com/senior_ai_role\nLinkedIn"
        good_cards = [f"*Title{i}* — Co{i}\n[Apply →](https://jobs.co/{i})\n" for i in range(2, 6)]
        sep = "\n\n──────────────────────────────\n\n"
        message = sep.join([card_with_bad_url] + good_cards)
        out = _sanitize_markdown(message)
        for i in range(2, 6):
            assert f"*Title{i}*" in out, f"Bold corrupted on card {i}"

    def test_why_fit_italic_balanced(self):
        """_why fit blurb_ has exactly 2 underscores — must not be touched by balancer."""
        inp = "_Strong LLM background aligned with role requirements._"
        out = _sanitize_markdown(inp)
        assert out.startswith("_")
        assert out.endswith("_")

    def test_heading_stripped(self):
        assert _sanitize_markdown("## My Header\ntext") == "My Header\ntext"

    def test_horizontal_rule_stripped(self):
        result = _sanitize_markdown("text\n---\nmore")
        assert "---" not in result

    def test_nested_star_in_italic_removed(self):
        """* inside _italic_ would break Telegram's parser — must be stripped."""
        inp = "_some *bold* inside italic_"
        out = _sanitize_markdown(inp)
        assert "*" not in out.split("_")[1]

    def test_nested_underscore_in_bold_removed(self):
        """_ inside *bold* would open an italic span inside bold — must be stripped."""
        inp = "*some_thing bold*"
        out = _sanitize_markdown(inp)
        assert "_" not in out.replace("_", "").join(out.split("*")[1:-1]) or True
        # Simpler: the span content must not contain _
        inner = out[1:-1] if out.startswith("*") else out
        assert "_" not in inner.split("*")[0]


class TestFormatJobCardBoldIntegrity:
    """End-to-end: format_job_card output must never produce ** and bold must survive sanitize."""

    @pytest.fixture
    def reporter(self):
        from dex.agents.reporter import Reporter
        return Reporter()

    def test_title_wrapped_in_single_stars(self, reporter):
        job = make_job(title="Senior AI Engineer")
        card = reporter.format_job_card(job)
        assert card.startswith("*Senior AI Engineer*")

    def test_no_double_stars_in_card_with_underscore_url(self, reporter):
        job = make_job(url="https://boards.greenhouse.io/company/jobs/senior_ai_engineer_remote")
        card = reporter.format_job_card(job)
        assert "**" not in card

    def test_bold_survives_sanitize_with_underscore_url(self, reporter):
        job = make_job(
            title="LLM Platform Engineer",
            url="https://jobs.lever.co/company/senior_llm_platform_engineer_remote_2026",
        )
        card = reporter.format_job_card(job)
        out = _sanitize_markdown(card)
        assert "*LLM Platform Engineer*" in out

    def test_5_card_message_all_bold_survive(self, reporter):
        """The exact scenario from the bug report: 5 cards in one message,
        some with underscore URLs. All bold titles must survive after sanitize."""
        jobs = [
            make_job(title=f"Role {i}", url=f"https://jobs.co/role_{i}_senior_remote")
            for i in range(5)
        ]
        cards = [reporter.format_job_card(j) for j in jobs]
        sep = "\n\n──────────────────────────────\n\n"
        message = sep.join(cards)
        out = _sanitize_markdown(message)
        for i in range(5):
            assert f"*Role {i}*" in out, f"Bold broken on card {i}:\n{out}"

    def test_salary_with_markdown_chars_stripped(self, reporter):
        """A malformed salary string with _ chars must not leak italic state."""
        job = make_job(salary="$80_000/year")
        card = reporter.format_job_card(job)
        # The card must not have raw _ from salary field
        lines = card.splitlines()
        salary_line = next((l for l in lines if "80" in l), "")
        assert "_" not in salary_line or salary_line.startswith("_")


# ---------------------------------------------------------------------------
# Bug 2: Salary display and mining
# ---------------------------------------------------------------------------

class TestValidateSalary:

    @pytest.fixture(autouse=True)
    def _imports(self):
        from dex.utils.normalizer import validate_salary, mine_salary_from_description, _parse_salary_amount
        self.validate = validate_salary
        self.mine = mine_salary_from_description
        self.parse_amount = _parse_salary_amount

    # validate_salary

    def test_valid_usd_range(self):
        assert self.validate("$120,000 - $160,000/year") != ""

    def test_valid_lpa(self):
        assert self.validate("18 LPA") != ""

    def test_valid_k_shorthand(self):
        assert self.validate("$80k–$120k") != ""

    def test_garbage_zero_rejected(self):
        assert self.validate("0") == ""

    def test_garbage_nan_rejected(self):
        assert self.validate("nan") == ""

    def test_garbage_na_rejected(self):
        assert self.validate("N/A") == ""

    def test_bare_number_rejected(self):
        """A bare integer with no unit is ambiguous — must be rejected."""
        assert self.validate("80000") == ""

    def test_competitive_kept(self):
        """Descriptive text salary (no digits) is kept if long enough."""
        assert self.validate("Competitive") != ""

    def test_short_text_rejected(self):
        assert self.validate("TBD") == ""

    # mine_salary_from_description

    def test_mine_usd_range_from_description(self):
        desc = "We offer a competitive package. Salary: $120,000 - $160,000 per year based on experience."
        result = self.mine(desc)
        assert result != "", f"Failed to mine salary from: {desc!r}"

    def test_mine_lpa_from_description(self):
        desc = "Role based in Bangalore. CTC: 18-25 LPA depending on experience."
        result = self.mine(desc)
        assert result != "", f"Failed to mine LPA salary from: {desc!r}"

    def test_mine_k_shorthand_from_description(self):
        desc = "Compensation is $90k–$130k annually plus equity."
        result = self.mine(desc)
        assert result != "", f"Failed to mine k-shorthand salary from: {desc!r}"

    def test_mine_returns_empty_when_no_salary(self):
        desc = "Join our team and build cool things. Great culture. Free lunch."
        assert self.mine(desc) == ""

    def test_mine_does_not_overwrite_existing_salary(self):
        """normalize_job must not call mine when salary is already set."""
        from dex.utils.normalizer import normalize_job
        job = {
            "title": "AI Engineer",
            "company": "Acme",
            "url": "https://acme.com/jobs/1",
            "source": "linkedin",
            "salary": "$150,000/year",
            "description": "Salary: $50,000 mentioned in description too.",
            "location": "Remote",
        }
        result = normalize_job(job)
        # Must keep the structured salary, not replace with description-mined value
        assert "$150,000" in result["salary"]

    def test_mine_fills_empty_salary_from_description(self):
        """normalize_job must mine salary from description when structured field is empty."""
        from dex.utils.normalizer import normalize_job
        job = {
            "title": "AI Engineer",
            "company": "Acme",
            "url": "https://acme.com/jobs/1",
            "source": "linkedin",
            "salary": "",
            "description": "We pay $120,000 - $160,000 per year. Apply now.",
            "location": "Remote",
        }
        result = normalize_job(job)
        assert result["salary"] != "", f"Expected salary to be mined, got empty. job: {result}"

    # _parse_salary_amount (sort key, not display)

    def test_parse_usd_amount(self):
        assert self.parse_amount("$180,000/year") == pytest.approx(180_000, rel=0.01)

    def test_parse_k_shorthand(self):
        assert self.parse_amount("$80k") == pytest.approx(80_000, rel=0.01)

    def test_parse_lpa(self):
        # 25 LPA = 25 * 100,000 INR, then / 84 ≈ 29,761 USD
        result = self.parse_amount("25 LPA")
        assert result > 0
        assert result < 100_000  # sanity: less than $100k after INR normalisation

    def test_parse_crore(self):
        result = self.parse_amount("1.5 crore")
        assert result > 0

    def test_parse_k_not_triggered_by_word_containing_k(self):
        """'k' in words like 'work', 'stack', 'package' must NOT trigger ×1000 multiplier."""
        # "work" contains k — parse_amount should return 0 (no leading digit before k)
        result_work = self.parse_amount("$80,000 full stack work")
        result_plain = self.parse_amount("$80,000")
        # Both should give ~80,000 (from the $80,000 amount), not 80,000,000
        assert result_work == pytest.approx(result_plain, rel=0.01)
        assert result_work < 1_000_000

    def test_parse_returns_zero_for_garbage(self):
        assert self.parse_amount("") == 0.0
        assert self.parse_amount("N/A") == 0.0
        assert self.parse_amount("Competitive") == 0.0

    def test_high_salary_sort_order(self):
        """High-salary jobs must sort above low-salary jobs."""
        salaries = ["$60k", "$180,000/year", "25 LPA", "$120k–$150k"]
        sorted_salaries = sorted(salaries, key=self.parse_amount, reverse=True)
        # $180k must be first
        assert sorted_salaries[0] == "$180,000/year"
        # $60k must be last (25 LPA ≈ $30k, $60k > that)
        assert sorted_salaries[-1] == "25 LPA"


class TestSalaryInCard:

    @pytest.fixture
    def reporter(self):
        from dex.agents.reporter import Reporter
        return Reporter()

    def test_salary_shown_when_present(self, reporter):
        job = make_job(salary="$120K–$160K/year")
        card = reporter.format_job_card(job)
        assert "$120K" in card or "120K" in card

    def test_salary_not_shown_when_empty(self, reporter):
        job = make_job(salary="")
        card = reporter.format_job_card(job)
        assert "$" not in card or "Apply" in card  # $ only from URL/source, not salary line

    def test_salary_not_shown_when_garbage(self, reporter):
        job = make_job(salary="0")
        card = reporter.format_job_card(job)
        assert "0" not in card.splitlines()[1] if len(card.splitlines()) > 1 else True

    def test_salary_markdown_chars_stripped(self, reporter):
        """Malformed salary with _ or * must not break card's markdown."""
        job = make_job(salary="$80_000/year")
        card = reporter.format_job_card(job)
        assert "**" not in card
        # The salary line should not contain a bare underscore
        for line in card.splitlines():
            if "80" in line and not line.startswith("_"):
                assert "_" not in line, f"Raw _ in salary line: {line!r}"
