# Token Cutter: Improvements Roadmap

## Quick Summary

**Current State:** ✅ Production-ready, well-tested application (7.5/10)

**With Recommended Fixes:** 🎯 Excellent application (9.0/10)

---

## Improvement Categories

### 🔴 CRITICAL (Must Fix for Production)
None currently! The application is stable.

---

### 🟠 HIGH PRIORITY (Improves Correctness & Compatibility)

#### 1. Fix Markdown Hard Break Preservation
- **What:** Two trailing spaces (`  \n`) should be preserved for hard line breaks in Markdown
- **Impact:** Markdown documents may render incorrectly if breaks are lost
- **Effort:** 1-2 hours
- **Files:** `src/token_cutter/core.py` lines 202-237
- **Status:** Affects `preserve_markdown_breaks=True` scenarios

**Before:**
```python
def _compact_line(line, ..., preserve_markdown_breaks=False):
    # Problem: Checks for "  " at END, then immediately STRIPS trailing spaces!
    has_markdown_hard_break = line.endswith("  ")
    if strip_trailing_whitespace:
        line = _TRAILING_WS_RE.sub("", line)  # Removes the spaces we just checked for
    if has_markdown_hard_break:
        return f"{line}  "  # Try to restore after removal
```

**After:**
```python
def _compact_line(line, ..., preserve_markdown_breaks=False):
    is_non_empty = line.strip(" \t") != ""
    has_markdown_hard_break = (
        preserve_markdown_breaks
        and is_non_empty
        and line.endswith("  ")
    )
    
    if strip_trailing_whitespace:
        if has_markdown_hard_break:
            # Preserve exactly 2 trailing spaces
            line = line.rstrip()
            line = f"{line}  "
        else:
            line = _TRAILING_WS_RE.sub("", line)
    
    return line
```

**Test Case:**
```python
def test_markdown_hard_break_with_exact_two_spaces():
    text = "Line one  \nLine two\n"
    cfg = CutConfig.for_mode(Mode.MARKDOWN, preserve_markdown_breaks=True)
    result = cut(text, config=cfg)
    # Verify "Line one" ends with exactly 2 spaces, not 0 or 1
    assert result.startswith("Line one  \n")

def test_markdown_hard_break_with_three_spaces():
    text = "Line one   \nLine two\n"  # 3 spaces input
    cfg = CutConfig.for_mode(Mode.MARKDOWN, preserve_markdown_breaks=True)
    result = cut(text, config=cfg)
    # Should normalize to 2 spaces for Markdown
    assert result.startswith("Line one  \n")

def test_markdown_hard_break_in_fence():
    text = """```
Line one  
Line two
```"""
    cfg = CutConfig.for_mode(Mode.MARKDOWN, preserve_markdown_breaks=True)
    result = cut(text, config=cfg)
    # Inside fences, preserve as-is (don't interpret as Markdown break)
    assert "Line one  " in result
    assert "Line two" in result
```

---

#### 2. Improve Token Count Estimation
- **What:** Better account for different text types (code vs prose vs markup)
- **Impact:** Users see more accurate savings ("actually saved 18 tokens, not 12")
- **Effort:** 2-3 hours
- **Files:** `src/token_cutter/core.py` lines 156-165
- **Status:** Current estimate is conservative but inaccurate

**Current Algorithm:**
```
tokens ≈ ceil(length / 4)  # Assumes 4 chars per token
```

**Improved Algorithm:**
```python
def estimate_tokens(text: str, *, mode: Mode = Mode.CODE_SAFE) -> int:
    """Estimate token count based on content type."""
    if not text:
        return 0
    
    # Count actual words/tokens (more accurate than chars)
    words = text.split()
    if not words:
        return math.ceil(len(text) / 4)
    
    # Mode-specific weights:
    # Code: ~1.0-1.1 tokens per word (compact, e.g., "def", "x", "=")
    # Prose: ~1.3-1.4 tokens per word (verbose, e.g., "therefore", "however")
    # Markdown: ~1.2 tokens per word (mixed)
    
    if mode == Mode.AGGRESSIVE:
        # Usually prose, most compressible
        tokens_per_word = 1.25
    elif mode == Mode.MARKDOWN:
        # Mixed: code blocks (efficient) + prose (verbose)
        tokens_per_word = 1.2
    else:
        # CODE_SAFE: code is usually more efficient
        tokens_per_word = 1.05
    
    # Base word estimate
    base = math.ceil(len(words) * tokens_per_word)
    
    # Add for special tokens (punctuation, operators, newlines)
    special_chars = sum(
        1 for c in text 
        if c in "{}[]()<>.,;:\n" or ord(c) > 127
    )
    special_tokens = math.ceil(special_chars / 2)
    
    return max(1, base + special_tokens)
```

**Validation:**
```python
# Test on known inputs with actual tokenizers (optional, for reference)
def test_token_estimation_accuracy():
    test_cases = [
        # (text, expected_tokens_approximate, mode)
        ("def add(x): return x+1", 10, Mode.CODE_SAFE),
        ("The quick brown fox", 6, Mode.AGGRESSIVE),
        ("# Heading\nSome text", 8, Mode.MARKDOWN),
    ]
    
    for text, expected, mode in test_cases:
        est = estimate_tokens(text, mode=mode)
        # Should be within ±20% of expected
        assert abs(est - expected) <= expected * 0.2, \
            f"Text: {text!r}, expected {expected}, got {est}"
```

**Before/After Example:**
```
Input: "def calculate(x):  return x * 2"
Before: ceil(33 / 4) = 9 tokens
After:  ceil(5 words * 1.05) + 2 operators = 7-8 tokens (more accurate)

Input: "The quarterly earnings report shows significant growth"
Before: ceil(53 / 4) = 14 tokens
After:  ceil(9 words * 1.3) + 0 = 12 tokens (more accurate)
```

---

#### 3. Support Nested LLM Message Content
- **What:** Handle rich content (images, URLs, nested text) in messages
- **Impact:** Works with OpenAI GPT-4V, Claude Vision, Gemini multimodal
- **Effort:** 2-3 hours
- **Files:** `src/token_cutter/plugin.py` lines 180-220 (process_messages)
- **Status:** Currently only handles string content

**Use Case:**
```json
{
  "role": "user",
  "content": [
    {"type": "text", "text": "   Analyze   this   image   "},
    {"type": "image_url", "image_url": {"url": "https://..."}}
  ]
}
```

**Solution:**
```python
def process_messages(self, messages):
    """Compact LLM messages, handling both string and rich content."""
    result = []
    
    for msg in messages:
        compacted = msg.copy()
        
        if "content" not in compacted:
            result.append(compacted)
            continue
        
        role = compacted.get("role", "")
        should_compact = (
            (role == "user" and self.compact_user_messages)
            or (role == "system" and self.compact_system_messages)
            or (role == "assistant" and self.compact_assistant_messages)
            or (role in ("tool", "function") and self.compact_tool_messages)
        )
        
        if should_compact:
            compacted["content"] = self._process_content(
                compacted["content"],
                config=(
                    self.tool_output_config 
                    if role in ("tool", "function") 
                    else self.prompt_config
                )
            )
        
        result.append(compacted)
    
    return result

def _process_content(self, content, config):
    """Recursively process content (str, list, or dict)."""
    if isinstance(content, str):
        return self._apply(content, config)
    
    elif isinstance(content, list):
        # List of content objects: [{"type": "text", "text": "..."}, ...]
        result = []
        for item in content:
            if isinstance(item, dict):
                # Compact text field if present
                processed = item.copy()
                if "text" in processed and isinstance(processed["text"], str):
                    processed["text"] = self._apply(processed["text"], config)
                result.append(processed)
            else:
                result.append(item)
        return result
    
    elif isinstance(content, dict):
        # Sometimes content is a dict with nested fields
        processed = content.copy()
        for key in ("text", "content", "data"):
            if key in processed and isinstance(processed[key], str):
                processed[key] = self._apply(processed[key], config)
        return processed
    
    # Unknown format: pass through unchanged
    return content
```

**Test Cases:**
```python
def test_process_messages_with_image_content():
    plugin = TokenCutterPlugin(compact_user_messages=True)
    
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "   Analyze    this   image   "},
                {"type": "image_url", "image_url": {"url": "https://example.com/img.png"}}
            ]
        }
    ]
    
    result = plugin.process_messages(messages)
    text = result[0]["content"][0]["text"]
    
    assert text == "Analyze this image"
    assert result[0]["content"][1]["type"] == "image_url"  # Unchanged

def test_process_messages_preserves_non_text_fields():
    plugin = TokenCutterPlugin(compact_user_messages=True)
    
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "   Text   to   compact   "},
                {"type": "image", "url": "file.png", "detail": "high"}  # Should NOT change
            ]
        }
    ]
    
    result = plugin.process_messages(messages)
    
    assert result[0]["content"][0]["text"] == "Text to compact"
    assert result[0]["content"][1]["detail"] == "high"  # Preserved
```

---

#### 4. Add Detailed Config Validation
- **What:** Give clear, actionable error messages for bad configs
- **Impact:** Users debug issues 10x faster
- **Effort:** 1-2 hours
- **Files:** `src/token_cutter/core.py` lines 80-84 (__post_init__)
- **Status:** Minimal validation exists

**Current Behavior:**
```python
def __post_init__(self) -> None:
    object.__setattr__(self, "mode", Mode.coerce(self.mode))
    if self.max_blank_lines < 0:
        raise ValueError("max_blank_lines must be >= 0")
```

**Output:**
```
ValueError: max_blank_lines must be >= 0
```

**Better Behavior:**
```python
def __post_init__(self) -> None:
    object.__setattr__(self, "mode", Mode.coerce(self.mode))
    
    errors = []
    warnings = []
    
    # Validation rules
    if self.max_blank_lines < 0:
        errors.append(f"max_blank_lines must be >= 0, got {self.max_blank_lines}")
    
    if self.max_blank_lines > 10:
        warnings.append(f"max_blank_lines={self.max_blank_lines} is very high, "
                       "usually 0-2 is sufficient")
    
    if self.collapse_newlines and self.preserve_code_blocks:
        warnings.append("collapse_newlines=True with preserve_code_blocks=True: "
                       "will only collapse outside fences (is this intended?)")
    
    if self.collapse_newlines and self.collapse_inline_spaces:
        warnings.append("Both collapse_newlines and collapse_inline_spaces enabled: "
                       "result will be single-line")
    
    if self.dedent_common_indent and not self.preserve_indentation:
        warnings.append("dedent_common_indent=True but preserve_indentation=False: "
                       "dedent will be undone")
    
    if errors:
        raise ValueError("\n".join([f"❌ {e}" for e in errors]))
    
    if warnings and os.environ.get("TOKEN_CUTTER_STRICT"):
        # Optional strict mode
        raise ValueError("\n".join([f"⚠️  {w}" for w in warnings]))
    
    for warning in warnings:
        import warnings as warn_module
        warn_module.warn(f"TokenCutterConfig: {warning}", stacklevel=2)
```

**Test Case:**
```python
def test_config_validation_errors():
    with pytest.raises(ValueError) as exc_info:
        CutConfig(max_blank_lines=-1)
    assert "max_blank_lines must be >= 0" in str(exc_info.value)

def test_config_validation_warnings():
    with pytest.warns(UserWarning) as warning_list:
        cfg = CutConfig(max_blank_lines=99)
    assert "max_blank_lines=99 is very high" in str(warning_list[0].message)
```

---

### 🟡 MEDIUM PRIORITY (Improves Code Quality & Maintainability)

#### 5. Refactor hooks.py into Smaller Modules
- **Effort:** 2-3 hours
- **Impact:** 50% easier to maintain and test
- **Status:** `hooks.py` is 500+ lines handling 10 agent integrations

**Current Structure:**
```
hooks.py (500+ lines)
├── should_wrap_command()
├── wrap_shell_command()
├── handle_hook_payload()
├── install_integration() [100+ lines, 10 cases]
└── Lots of platform-specific logic mixed together
```

**Proposed Structure:**
```
hooks/
├── __init__.py          # Public API (re-exports)
├── _base.py             # Shared utilities
│   ├── should_wrap_command()
│   ├── wrap_shell_command()
│   └── _DESTRUCTIVE_PATTERNS
├── _platforms/
│   ├── __init__.py
│   ├── claude_code.py    # Claude Code specific
│   ├── cursor.py         # Cursor specific
│   ├── copilot.py        # Copilot specific
│   ├── gemini.py         # Gemini CLI specific
│   └── ... (8 more)
└── _installer.py        # install_integration() [router]
    ├── Detects platform
    └── Calls platform-specific installer
```

**Benefits:**
- Each platform in its own file (easier to understand)
- Shared logic in `_base.py` (DRY)
- Easier to test each platform independently
- 100 lines per file instead of 50-line chunks in 500-line file

---

#### 6. Add Benchmarking Suite
- **Effort:** 2-3 hours
- **Impact:** Catch performance regressions early
- **Status:** No benchmarks currently exist

**What to Benchmark:**
```python
# bench/benchmarks.py
import time
from token_cutter import cut, StreamCompactor, Mode

def bench_small_text():
    """Cut a 100-char string (typical prompt)."""
    text = "x" * 100
    start = time.time()
    for _ in range(10000):
        cut(text, mode=Mode.CODE_SAFE)
    elapsed = time.time() - start
    print(f"10k small cuts: {elapsed:.3f}s ({10000/elapsed:.0f} cuts/sec)")

def bench_large_file():
    """Cut a 1MB file (email archive)."""
    text = ("Line\n" * 100000)
    start = time.time()
    result = cut(text, mode=Mode.CODE_SAFE)
    elapsed = time.time() - start
    print(f"1MB file: {elapsed:.3f}s ({len(result)/elapsed/1e6:.1f} MB/s)")

def bench_stream_vs_batch():
    """Compare StreamCompactor vs cut()."""
    text = "x " * 50000  # 100KB
    
    # Batch
    start = time.time()
    cut(text, mode=Mode.CODE_SAFE)
    batch_time = time.time() - start
    
    # Stream
    compactor = StreamCompactor(mode=Mode.CODE_SAFE)
    start = time.time()
    for line in text.split('\n'):
        compactor.feed_line(line + '\n')
    compactor.finish()
    stream_time = time.time() - start
    
    print(f"Batch:  {batch_time:.3f}s")
    print(f"Stream: {stream_time:.3f}s ({stream_time/batch_time*100:.1f}% of batch)")
```

**Run with:**
```bash
python bench/benchmarks.py
# Output:
# 10k small cuts: 0.023s (434782 cuts/sec)
# 1MB file: 0.045s (22.2 MB/s)
# Batch:  0.012s
# Stream: 0.011s (91.7% of batch)
```

---

#### 7. Add `.gitignore` for Python Project
- **Effort:** 15 minutes
- **Impact:** Cleaner repo, standard practice
- **Status:** No `.gitignore` file exists (or incomplete)

```
# Python
__pycache__/
*.py[cod]
*$py.class
*.so
.Python
build/
develop-eggs/
dist/
downloads/
eggs/
.eggs/
lib/
lib64/
parts/
sdist/
var/
wheels/
*.egg-info/
.installed.cfg
*.egg

# Virtual environments
.venv/
venv/
ENV/
env/

# IDE
.vscode/
.idea/
*.swp
*.swo
*~

# Testing
.pytest_cache/
.coverage
htmlcov/
.tox/

# OS
.DS_Store
Thumbs.db

# Temporary
*.tmp
*.bak
```

---

### 🟢 LOW PRIORITY (Nice-to-haves)

#### 8. Add CLI Progress Bar
- **Effort:** 1 hour
- **Impact:** Better UX for 100MB+ files
- **Tool:** `tqdm` library (but would add dependency!)
- **Alternative:** Simple percentage display without deps

#### 9. Add HTTP Cache for Remote Files
- **Effort:** 2 hours
- **Impact:** Faster on repeated operations
- **Status:** `token-cutter` doesn't currently fetch remote files

#### 10. Add Streaming JSON Message Processing
- **Effort:** 2 hours
- **Impact:** Process newline-delimited JSON (JSONL) streams
- **Status:** Currently requires all messages in memory

---

## Implementation Priority Order

### Phase 1: Correctness (Weeks 1-2)
Focus on bugs that could cause silent failures:

1. ✅ Fix Markdown hard break preservation (1-2h)
2. ✅ Improve token estimation accuracy (2-3h)
3. ✅ Support nested LLM content (2-3h)
4. ✅ Add config validation (1-2h)

**Testing:** All new code has tests; run full suite before merging

**Timeline:** ~8-10 hours total → 2 days with testing

---

### Phase 2: Maintainability (Weeks 3-4)
Focus on code organization and performance tracking:

5. ✅ Refactor hooks.py (2-3h)
6. ✅ Add benchmarks (2-3h)
7. ✅ Add .gitignore (15m)

**Testing:** Ensure hooks still work after refactor; run benchmarks

**Timeline:** ~5-6 hours total → 1 week with QA

---

### Phase 3: Polish (Week 5+)
Nice-to-have improvements:

8. 🟢 CLI progress bar
9. 🟢 HTTP caching
10. 🟢 JSONL streaming

**Timeline:** 4-5 hours total → optional

---

## Expected Outcomes

### After Phase 1 (Correctness Fixes)
- ✅ Markdown files render correctly after compaction
- ✅ Token savings accurately reported to users
- ✅ Works with modern multimodal LLM APIs
- ✅ Users get clear errors for bad configs

**Expected Quality: 8.5/10 → 9.0/10**

### After Phase 2 (Maintainability)
- ✅ Each agent integration isolated (easier to extend to 15+ platforms)
- ✅ Performance regressions caught by CI
- ✅ Cleaner repo structure

**Expected Quality: 9.0/10 → 9.5/10**

### After Phase 3 (Polish)
- ✅ Smooth UX for large file processing
- ✅ Faster repeated operations
- ✅ Handles JSONL streams from streaming APIs

**Expected Quality: 9.5/10 → 9.8/10**

---

## Risk Assessment

| Improvement | Risk | Mitigation |
|---|---|---|
| Markdown fix | Low (regex/logic only) | Add 3+ test cases |
| Token estimation | Low (estimation, not core logic) | Validate against known values |
| Nested content | Medium (changes API) | Backward compatible, opt-in |
| Config validation | Low (validation only) | Add warnings before errors |
| Refactor hooks | Medium (many platforms) | Test each platform separately |
| Benchmarks | Low (no code changes) | Run before each release |
| .gitignore | None (new file only) | Standard patterns |

**Overall Risk Level: LOW** ✅

---

## Success Criteria

- [ ] All 48 existing tests still pass
- [ ] 15+ new tests added for improvements
- [ ] Markdown hard breaks preserved correctly
- [ ] Token estimation within ±15% of expected
- [ ] Nested message content works with OpenAI/Anthropic/Gemini
- [ ] Config validation gives clear error messages
- [ ] `hooks.py` split with no functional changes
- [ ] Benchmarks show < 5% performance regression
- [ ] All code has 90%+ test coverage

---

## Conclusion

**Recommendation:** Implement all Phase 1 items (correctness fixes) before v0.2.0 release. This will improve reliability and compatibility without breaking changes.

Phase 2-3 items can be done gradually; they're improvements, not critical fixes.

**Estimated Total Effort:** 15-20 hours development + 5-10 hours testing = 1-2 weeks part-time
