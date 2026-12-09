"""Minimal Playwright page double with a synthetic accessibility tree.

The shape mirrors only what the pipeline uses: role/label/text locators,
``count``/``first``/``last``/``nth``, click/fill/check, and a tiny CSS subset
for Gmail's class-based containers. No network, no browser, no Google.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Iterator, Sequence


FORM_ROLES = {"textbox", "checkbox", "radio", "combobox", "searchbox"}


class Node:
    def __init__(
        self,
        role: str = "generic",
        name: str = "",
        *,
        tag: str | None = None,
        text: str = "",
        checked: bool = False,
        visible: bool = True,
        href: str | None = None,
        attrs: dict[str, str] | None = None,
        cls: str | None = None,
        children: Sequence["Node"] = (),
        action: Callable[["FakePage"], None] | None = None,
    ) -> None:
        self.role = role
        self.name = name
        self.tag = tag or ("input" if role in FORM_ROLES else "div")
        self.text = text
        self.checked = checked
        self.visible = visible
        self.href = href
        self.attrs = dict(attrs or {})
        if cls:
            self.attrs["class"] = cls
        self.children = list(children)
        self.action = action
        self.value: str | None = None
        for child in self.children:
            child.parent = self
        self.parent: Node | None = None

    def descendants(self) -> Iterator["Node"]:
        for child in self.children:
            yield child
            yield from child.descendants()

    def own_text(self) -> str:
        if self.text:
            return self.text
        if self.role in {"button", "link", "checkbox", "radio", "heading", "row", "tab"}:
            return self.name
        return ""


def _matches(value: str | None, matcher: Any) -> bool:
    if matcher is None:
        return True
    text = value or ""
    if hasattr(matcher, "search"):
        return matcher.search(text) is not None
    return str(matcher).casefold() in text.casefold()


class FakeLocator:
    def __init__(self, page: "FakePage", nodes: Sequence[Node]) -> None:
        self.page = page
        self.nodes = list(nodes)

    @property
    def first(self) -> "FakeLocator":
        return FakeLocator(self.page, self.nodes[:1])

    @property
    def last(self) -> "FakeLocator":
        return FakeLocator(self.page, self.nodes[-1:])

    def nth(self, index: int) -> "FakeLocator":
        return FakeLocator(self.page, self.nodes[index : index + 1])

    def count(self) -> int:
        return len(self.nodes)

    def is_visible(self) -> bool:
        return any(node.visible for node in self.nodes)

    def _node(self) -> Node:
        for node in self.nodes:
            if node.visible:
                return node
        if self.nodes:
            return self.nodes[0]
        raise RuntimeError("no matching node")

    def click(self, timeout: int | None = None) -> None:
        node = self._node()
        if not node.visible:
            raise RuntimeError(f"{node.name!r} is not visible")
        self.page._click(node)

    def fill(self, value: str) -> None:
        node = self._node()
        node.value = value
        self.page.fills.append((node.name or node.attrs.get("label", ""), value))

    def check(self, timeout: int | None = None) -> None:
        node = self._node()
        node.checked = True
        self.page.clicks.append(f"check:{node.name}")

    def is_checked(self) -> bool:
        return bool(self._node().checked)

    def get_attribute(self, name: str) -> str | None:
        node = self._node()
        if name == "href":
            return node.href
        return node.attrs.get(name)

    def inner_text(self) -> str:
        node = self._node()
        if node.role == "body":
            return self.page.all_text()
        if node.text:
            return node.text
        parts = [node.name] if node.name else []
        parts.extend(child.own_text() for child in node.descendants())
        return " ".join(part for part in parts if part)

    def text_content(self) -> str:
        return self.inner_text()

    def get_by_role(self, role: str, name: Any = None) -> "FakeLocator":
        matches = [
            node
            for parent in self.nodes
            for node in parent.descendants()
            if node.role.casefold() == role.casefold() and _matches(node.name, name)
        ]
        return FakeLocator(self.page, matches)

    def locator(self, selector: str) -> "FakeLocator":
        matches = [
            node
            for parent in self.nodes
            for node in parent.descendants()
            if self.page._selector_matches(node, selector)
        ]
        return FakeLocator(self.page, matches)


class FakeKeyboard:
    def __init__(self) -> None:
        self.presses: list[str] = []

    def press(self, key: str) -> None:
        self.presses.append(key)


class FakeDownload:
    def __init__(self, page: "FakePage", name: str, payload: bytes) -> None:
        self.page = page
        self.suggested_filename = name
        self.payload = payload
        self.saved_to: Path | None = None

    def save_as(self, path: str) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.payload)
        self.saved_to = target


class _DownloadContext:
    def __init__(self, page: "FakePage", download: FakeDownload | None) -> None:
        self.page = page
        self.value = download

    def __enter__(self) -> "_DownloadContext":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class FakePage:
    def __init__(self, nodes: Sequence[Node] = (), url: str = "about:blank") -> None:
        self.url = url
        self.body = Node(role="body", tag="body")
        self.body.page = self  # type: ignore[attr-defined]
        self.set_nodes(nodes)
        self.clicks: list[str] = []
        self.fills: list[tuple[str, str]] = []
        self.gotos: list[str] = []
        self.screenshots: list[str] = []
        self.extra_text = ""
        self.goto_handlers: list[tuple[str, Callable[["FakePage"], None]]] = []
        self.keyboard = FakeKeyboard()
        self.next_download: FakeDownload | None = None
        self.signed_in_email: str | None = None

    def set_nodes(self, nodes: Sequence[Node], url: str | None = None) -> None:
        self.body.children = list(nodes)
        for node in self.body.children:
            node.parent = self.body
        if url is not None:
            self.url = url

    def on_goto(self, prefix: str, handler: Callable[["FakePage"], None]) -> None:
        self.goto_handlers.append((prefix, handler))

    def _flat(self) -> list[Node]:
        return list(self.body.descendants())

    def all_text(self) -> str:
        parts = [self.extra_text]
        parts.extend(node.own_text() for node in self._flat() if node.visible)
        return "\n".join(part for part in parts if part)

    def _selector_matches(self, node: Node, selector: str) -> bool:
        selector = selector.strip()
        if selector == "body":
            return node.role == "body"
        if selector.startswith("#"):
            return node.attrs.get("id") == selector[1:]
        match = re.match(r"^([a-zA-Z0-9]+)(?:\.([\w-]+))?(?:\[(.*)\])?$", selector)
        if not match:
            return False
        tag, cls, attributes = match.groups()
        if node.tag.casefold() != tag.casefold():
            return False
        if cls and cls not in (node.attrs.get("class") or "").split():
            return False
        if attributes:
            for attribute_match in re.finditer(r'([\w-]+)\s*(\*?=)\s*"([^"]*)"', attributes):
                name, operator, expected = attribute_match.groups()
                actual = node.attrs.get(name) or (node.href if name == "href" else "") or ""
                if operator == "*=":
                    if expected.casefold() not in actual.casefold():
                        return False
                elif actual != expected:
                    return False
        return True

    def get_by_role(self, role: str, name: Any = None) -> FakeLocator:
        return FakeLocator(
            self,
            [
                node
                for node in self._flat()
                if node.role.casefold() == role.casefold() and _matches(node.name, name)
            ],
        )

    def get_by_label(self, name: Any) -> FakeLocator:
        return FakeLocator(
            self,
            [
                node
                for node in self._flat()
                if node.role in FORM_ROLES
                and (_matches(node.attrs.get("label"), name) or _matches(node.name, name))
            ],
        )

    def get_by_text(self, text: Any, exact: bool = False) -> FakeLocator:
        matches = []
        for node in self._flat():
            value = node.text or node.name
            if not value:
                continue
            if hasattr(text, "search"):
                if text.search(value):
                    matches.append(node)
            elif exact:
                if value == text:
                    matches.append(node)
            elif str(text).casefold() in value.casefold():
                matches.append(node)
        return FakeLocator(self, matches)

    def locator(self, selector: str) -> FakeLocator:
        if selector == "body":
            return FakeLocator(self, [self.body])
        return FakeLocator(self, [node for node in self._flat() if self._selector_matches(node, selector)])

    def goto(self, url: str, wait_until: str | None = None) -> None:
        self.url = url
        self.gotos.append(url)
        for prefix, handler in self.goto_handlers:
            if prefix in url:
                handler(self)
                return

    def wait_for_load_state(self, state: str | None = None, timeout: int | None = None) -> None:
        return None

    def wait_for_timeout(self, milliseconds: int) -> None:
        return None

    def screenshot(self, path: str, full_page: bool = True) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        self.screenshots.append(str(target))

    @property
    def accessibility(self) -> Any:
        raise AttributeError("fakes have no accessibility snapshot")

    def expect_download(self, timeout: int | None = None) -> _DownloadContext:
        return _DownloadContext(self, self.next_download)

    def _click(self, node: Node) -> None:
        self.clicks.append(node.name or node.role)
        if node.role in {"checkbox", "radio"}:
            node.checked = True
        if node.action is not None:
            node.action(self)


def screen(nodes: Sequence[Node], text: str = "") -> Callable[[FakePage], None]:
    def apply(page: FakePage) -> None:
        page.set_nodes(nodes)
        page.extra_text = text

    return apply


def show(page: FakePage, nodes: Sequence[Node], *, url: str | None = None, text: str = "") -> None:
    page.set_nodes(nodes, url=url)
    page.extra_text = text
