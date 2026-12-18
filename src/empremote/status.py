from urllib.request import urlopen

from bs4 import BeautifulSoup
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .jobs import Job

URL = "https://about.empornium.sx/"


def parse_status(html):
    page = BeautifulSoup(html, "html.parser")
    heading = page.select_one(".panel-title")
    summary = heading.find(string=True, recursive=False).strip()
    messages = [p.get_text(" ", strip=True) for p in page.select(".panel-body")]
    services = [
        (
            h.find(string=True, recursive=False).strip(),
            h.select_one(".label").get_text(strip=True),
            h.parent.p.get_text(" ", strip=True),
        )
        for h in page.select("h4:has(.label)")
    ]
    return summary, heading.small.get_text(strip=True), messages, services


def fetch_status(*, report):
    report(f"GET {URL}")
    with urlopen(URL, timeout=30) as response:
        data = response.read()
        report(f"HTTP {response.status} parsing {len(data):,} bytes", 1, 2)
        result = parse_status(data)
        report(f"Read {len(result[3])} services and {len(result[2])} notices", 2, 2)
        return result


class Status(QWidget):
    def __init__(self, activity):
        super().__init__()
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.summary = QLabel()
        font = self.summary.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 1.3)
        self.summary.setFont(font)
        row.addWidget(self.summary, 1)
        self.age = QLabel()
        row.addWidget(self.age)
        refresh = QPushButton("Refresh")
        row.addWidget(refresh)
        self.message = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.message)
        self.table = QTreeWidget(rootIsDecorated=False, alternatingRowColors=True)
        self.table.setHeaderLabels(["Service", "State", "Details"])
        self.table.setColumnWidth(0, 260)
        layout.addWidget(self.table)
        self.job = Job(refresh, activity)
        refresh.clicked.connect(self.refresh)
        self.refresh()

    def refresh(self):
        self.job.start("Service status", fetch_status, self.render)

    def render(self, data):
        summary, age, messages, services = data
        self.summary.setText(summary)
        self.age.setText(age)
        self.message.setText("\n".join(messages))
        self.message.setVisible(bool(messages))
        self.table.clear()
        self.table.setColumnHidden(2, not any(row[2] for row in services))
        for service, state, details in services:
            item = QTreeWidgetItem(self.table, [service, state, details])
            if state == "Offline":
                item.setForeground(1, QColor("#f16d75"))
