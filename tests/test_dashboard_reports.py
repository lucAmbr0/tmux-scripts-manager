import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from dashboard import Dashboard, format_interval


class DashboardReportRenderingTests(unittest.TestCase):
    def test_format_interval_uses_hours_minutes_seconds_and_omits_zero(self):
        self.assertEqual(format_interval(45), "every 45s")
        self.assertEqual(format_interval(300), "every 5m")
        self.assertEqual(format_interval(1800), "every 30m")
        self.assertEqual(format_interval(3600), "every 1h")
        self.assertEqual(format_interval(3645), "every 1h 45s")
        self.assertEqual(format_interval(5445), "every 1h 30m 45s")

    def test_reports_render_with_label_value_dots_colors_and_sorting(self):
        with tempfile.TemporaryDirectory() as temporary:
            logs = Path(temporary)
            dashboard = Dashboard(logs)
            dashboard.set_tasks(
                {"sample-script": {"name": "Sample", "interval": 5445}}
            )
            dashboard.report("sample-script", "Uptime 24h", "100%", color="green")
            dashboard.report(
                "sample-script", "<script>alert(1)</script>", "<b>value</b>"
            )
            server = dashboard.start_server(0)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            base_url = f"http://127.0.0.1:{server.server_port}"

            with urlopen(base_url, timeout=3) as response:
                page = response.read().decode("utf-8")
            with urlopen(f"{base_url}/api/status", timeout=3) as response:
                statuses = json.loads(response.read())

            req = Request(
                f"{base_url}/api/report/sample-script",
                data=json.dumps(
                    {"key": "Status", "value": "offline", "color": "purple"}
                ).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as ctx:
                urlopen(req, timeout=3)
            self.assertEqual(ctx.exception.code, 400)

        self.assertIn(">SCRIPT<", page)
        self.assertIn(">LABEL<", page)
        self.assertIn(">VALUE<", page)
        self.assertIn(">ACTIONS<", page)
        self.assertIn("every 1h 30m 45s", page)
        self.assertIn('class="report-key"', page)
        self.assertIn('class="report-dots"', page)
        self.assertIn('class="report-value value-green"', page)
        self.assertIn('class="report-value value-muted"', page)
        self.assertIn('data-sort="name"', page)
        self.assertIn('data-sort="state"', page)
        self.assertIn('data-sort="time"', page)
        self.assertIn(".actions{white-space:nowrap;vertical-align:top", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertEqual(
            statuses[0]["reports"],
            "<script>alert(1)</script>=<b>value</b>, Uptime 24h=100%",
        )
        self.assertEqual(
            statuses[0]["report_items"],
            {
                "Uptime 24h": "100%",
                "<script>alert(1)</script>": "<b>value</b>",
            },
        )
        self.assertEqual(
            statuses[0]["report_colors"],
            {
                "Uptime 24h": "green",
                "<script>alert(1)</script>": "muted",
            },
        )


    def test_finish_run_prunes_stale_report_keys_on_ok(self):
        with tempfile.TemporaryDirectory() as temporary:
            dashboard = Dashboard(Path(temporary))
            dashboard.set_tasks({"sample": {"name": "Sample", "interval": 60}})
            dashboard.start_run("sample")
            dashboard.report("sample", "OldLabel", "online", color="green")
            dashboard.finish_run("sample", "OK", 1.0)

            dashboard.start_run("sample")
            dashboard.report("sample", "NewLabel", "online", color="green")
            dashboard.finish_run("sample", "OK", 1.0)

            _, _, record = dashboard.snapshot()[0]
            self.assertEqual(record["reports"], {"NewLabel": "online"})
            self.assertEqual(record["report_colors"], {"NewLabel": "green"})


if __name__ == "__main__":
    unittest.main()
