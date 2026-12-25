import datetime
import os
import tempfile
import unittest
import unittest.mock

from aiohttp.test_utils import TestClient, TestServer

import c3queue

CSV = """ping,pong
2024-12-27 10:00:00,2024-12-27 10:05:00
not a date,2024-12-27 10:05:00
2025-12-27T10:00:00+00:00,2025-12-27T10:12:00+00:00
2025-12-28T01:30:00+00:00,2025-12-28T01:40:00+00:00
2025-12-28T11:00:00+00:00,2025-12-28T11:10:00+00:00
"""
DAY_1 = datetime.datetime(2026, 12, 27, 14, 32, tzinfo=c3queue.tz)


class C3QueueTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        csv_path = os.path.join(self.dir.name, "c3queue.csv")
        with open(csv_path, "w") as f:
            f.write(CSV)
        os.environ["C3QUEUE_DATA"] = csv_path
        os.environ.pop("C3QUEUE_DB", None)
        c3queue.C3SECRET = "secret"
        self.addCleanup(setattr, c3queue, "get_now", c3queue.get_now)
        self.now = DAY_1
        c3queue.get_now = lambda: self.now
        self.client = TestClient(TestServer(await c3queue.main()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def post(self, minutes_ago, duration, **extra):
        pong = self.now - datetime.timedelta(minutes=minutes_ago)
        ping = pong - datetime.timedelta(minutes=duration)
        return await self.client.post(
            "/pong",
            headers={"Authorization": "secret"},
            data={"ping": ping.isoformat(), "pong": pong.isoformat(), **extra},
        )

    async def current(self):
        return await (await self.client.get("/current.json")).json()

    async def text(self, url):
        response = await self.client.get(url)
        self.assertEqual(response.status, 200)
        return await response.text()

    async def test_import_keeps_day_0_and_1_and_runs_once(self):
        pings = [row["ping"] for row in c3queue.parse_data()]
        self.assertEqual(
            [(ping.year, ping.day, ping.hour) for ping in pings],
            [(2024, 27, 11), (2025, 27, 11), (2025, 28, 2)],
        )
        await c3queue.main()
        self.assertEqual(len(c3queue.parse_data()), 3)

    async def test_before_the_event(self):
        self.now = datetime.datetime(2026, 12, 22, 12, 0, tzinfo=c3queue.tz)
        current = await self.current()
        self.assertEqual(
            (current["running"], current["upcoming"], current["entrances"]),
            (False, True, []),
        )
        self.assertNotIn('class="cards"', await self.text("/"))
        self.assertNotIn('class="cards"', await self.text("/live"))

    async def test_after_the_event(self):
        await self.post(5, 7, location="Mitte")
        self.now = datetime.datetime(2026, 12, 28, 4, 0, tzinfo=c3queue.tz)
        current = await self.current()
        self.assertEqual(
            (current["running"], current["upcoming"], current["entrances"]),
            (False, False, []),
        )

    async def test_running_without_measurements(self):
        current = await self.current()
        self.assertTrue(current["running"])
        self.assertEqual(current["day"], 1)
        self.assertEqual(
            [(e["name"], e["state"], e["duration"]) for e in current["entrances"]],
            [("Mitte", "none", None), ("Ost", "none", None)],
        )
        text = await self.text("/")
        self.assertIn('class="cards"', text)
        for entrance in current["entrances"]:
            self.assertIn("openstreetmap.org/node/", entrance["map"])
            self.assertIn(f'href="{entrance["map"]}"', text)

    async def test_latest_measurement_per_entrance(self):
        await self.post(200, 30, location="Ost")
        await self.post(90, 20, location="Ost")
        await self.post(5, 7, location=" Mitte ")
        current = await self.current()
        mitte, ost = current["entrances"]
        self.assertEqual(
            (mitte["name"], mitte["duration"], mitte["age"], mitte["state"]),
            ("Mitte", 7, 5, "fresh"),
        )
        self.assertEqual(
            (ost["name"], ost["duration"], ost["age"], ost["state"]),
            ("Ost", 20, 90, "stale"),
        )
        self.assertEqual(mitte["time"], "2026-12-27T14:27:00+01:00")
        self.assertFalse(mitte["faster"] or ost["faster"] or current["same"])
        text = await self.text("/")
        self.assertLess(text.index("Mitte"), text.index("event-filter"))
        self.assertIn("1 h 30 min", " ".join(text.split()))
        self.assertTrue(text.split("<title>")[1].startswith("7 / 20 "))

    async def test_faster_needs_fresh_values_and_a_real_difference(self):
        await self.post(5, 35, location="Mitte")
        await self.post(60, 30, location="Ost")
        mitte, ost = (await self.current())["entrances"]
        self.assertEqual((mitte["faster"], ost["faster"]), (False, True))
        self.assertIn("card fresh faster", await self.text("/live"))
        await self.post(4, 31, location="Ost")
        current = await self.current()
        self.assertEqual([e["faster"] for e in current["entrances"]], [False, False])
        self.assertTrue(current["same"])
        self.assertNotIn("faster", await self.text("/live"))

    async def test_measurement_before_4am_belongs_to_the_previous_day(self):
        self.now = datetime.datetime(2026, 12, 27, 3, 30, tzinfo=c3queue.tz)
        await self.post(10, 5, location="Mitte")
        current = await self.current()
        self.assertEqual(current["day"], 0)
        self.assertEqual(current["entrances"][0]["state"], "fresh")
        self.now = DAY_1
        self.assertEqual((await self.current())["entrances"][0]["state"], "none")

    async def test_pong_without_or_with_unknown_location(self):
        self.assertEqual((await self.post(5, 7)).status, 201)
        self.assertEqual((await self.post(4, 3, location="")).status, 201)
        self.assertEqual((await self.post(4, 9, location="<West>")).status, 201)
        entrances = (await self.current())["entrances"]
        self.assertEqual(
            [(e["name"], e["duration"]) for e in entrances],
            [("Mitte", None), ("Ost", None), (None, 3), ("<West>", 9)],
        )
        self.assertEqual(
            [bool(e["map"]) for e in entrances], [True, True, False, False]
        )
        text = await self.text("/live")
        self.assertIn("&lt;West&gt;", text)
        self.assertNotIn("<West>", text)

    async def test_pong_requires_secret(self):
        response = await self.client.post(
            "/pong",
            headers={"Authorization": "wrong"},
            data={"ping": "2026-12-27 10:00", "pong": "2026-12-27 10:05"},
        )
        self.assertNotEqual(response.status, 201)
        self.assertEqual(len(c3queue.parse_data()), 3)

    async def test_data_download(self):
        await self.post(5, 7, location='Hall "H", left')
        lines = (await self.text("/data")).splitlines()
        self.assertEqual(lines[0], "ping,pong,location")
        self.assertEqual(lines[1], "2024-12-27 10:00:00,2024-12-27 10:05:00,")
        self.assertTrue(lines[4].endswith(',"Hall ""H"", left"'))

    async def test_filter_and_series_per_entrance(self):
        await self.post(5, 7, location="Mitte")
        await self.post(5, 9, location="Ost")
        text = await self.text("/")
        self.assertIn("40C3 Mitte", text)
        self.assertIn("40C3 Ost", text)
        self.assertNotIn("38C3", text.split('id="c3q"')[1].split('id="event-filter"')[0])
        text = await self.text("/?events=38C3&events=99C3")
        self.assertIn("38C3", text.split('id="c3q"')[1].split('id="event-filter"')[0])
        self.assertNotIn("40C3 Mitte", text)

    def test_chart_curve_stays_between_neighbouring_measurements(self):
        x = [0, 10, 11, 60, 61, 61, 300, 310]
        y = [40, 39, 2, 0, 35, 0, 0, 12]
        curve = list(c3queue.monotone_interpolate(x, y, 50))
        for point in zip(x, y):
            self.assertIn(point, curve)
        for cx, cy in curve:
            near = [b for a, b in zip(x, y) if a in (max(i for i in x if i <= cx), min(i for i in x if i >= cx))]
            self.assertTrue(min(near) <= cy <= max(near), (cx, cy))

    async def test_chart_uses_that_curve(self):
        calls = []
        interpolations = c3queue.pygal.interpolate.INTERPOLATIONS
        with unittest.mock.patch.dict(
            interpolations,
            {
                name: lambda *args, name=name, **kwargs: calls.append(name) or []
                for name in interpolations
            },
        ):
            for minutes_ago in (90, 60, 30):
                await self.post(minutes_ago, 7, location="Mitte")
            await self.text("/")
        self.assertEqual(set(calls), {"monotone"})

    async def test_no_chart_after_day_1(self):
        self.now = datetime.datetime(2026, 12, 28, 12, 0, tzinfo=c3queue.tz)
        await self.post(5, 7, location="Mitte")
        self.assertNotIn("Day 2", await self.text("/"))


if __name__ == "__main__":
    unittest.main()
