from __future__ import annotations

import json
import unittest

from KCDD.solver import solve, solve_batch, solve_batch_json


COMMON_EDGES = [
    {"edge_id": "edge_0", "node1": [0, 0], "node2": [1, 0], "base_duration_sec": 60},
    {"edge_id": "edge_1", "node1": [1, 0], "node2": [2, 0], "base_duration_sec": 60},
    {"edge_id": "edge_2", "node1": [2, 0], "node2": [2, 1], "base_duration_sec": 40},
    {"edge_id": "edge_3", "node1": [2, 1], "node2": [3, 1], "base_duration_sec": 50},
    {"edge_id": "edge_4", "node1": [1, 0], "node2": [2, 1], "base_duration_sec": 120},
]

COMMON_OBSTRUCTIONS = [
    {
        "edge_id": "edge_1",
        "edge": {"from": [1, 0], "to": [2, 0]},
        "start_time": "2026-06-10T08:00:00Z",
        "end_time": "2026-06-10T09:00:00Z",
        "speed_factor": 0.5,
    },
    {
        "edge_id": "edge_2",
        "edge": {"from": [2, 1], "to": [2, 0]},
        "start_time": "2026-06-10T08:15:00Z",
        "end_time": "2026-06-10T08:45:00Z",
        "speed_factor": 0.0,
    },
]


class SolverTests(unittest.TestCase):
    def assert_solve(self, case, expected):
        self.assertEqual(json.loads(solve(json.dumps(case))), expected)

    def test_pdf_example_1_fastest_route(self):
        case = {
            "start_coordinate": [0, 0],
            "end_coordinate": [3, 1],
            "start_time": "2026-06-10T08:30:00Z",
            "nodes": [[0, 0], [1, 0], [2, 0], [2, 1], [3, 1]],
            "edges": COMMON_EDGES,
            "obstructions": COMMON_OBSTRUCTIONS,
        }
        self.assert_solve(
            case,
            {
                "total_duration_sec": 230,
                "arrival_time": "2026-06-10T08:33:50Z",
                "path": ["edge_0", "edge_4", "edge_3"],
            },
        )

    def test_pdf_example_2_unreachable_destination(self):
        case = {
            "start_coordinate": [0, 0],
            "end_coordinate": [3, 3],
            "start_time": "2026-06-10T08:30:00Z",
            "nodes": [[0, 0], [1, 0], [2, 0], [2, 1], [3, 1]],
            "edges": COMMON_EDGES,
            "obstructions": COMMON_OBSTRUCTIONS,
        }
        self.assert_solve(
            case,
            {"total_duration_sec": None, "arrival_time": None, "path": []},
        )

    def test_pdf_example_3_cycles_instead_of_waiting(self):
        case = {
            "start_coordinate": [0, 0],
            "end_coordinate": [2, 0],
            "start_time": "2026-06-10T08:30:00Z",
            "nodes": [[0, 0], [1, 0], [2, 0]],
            "edges": [
                {
                    "edge_id": "edge_0",
                    "node1": [0, 0],
                    "node2": [1, 0],
                    "base_duration_sec": 10,
                },
                {
                    "edge_id": "edge_1",
                    "node1": [1, 0],
                    "node2": [2, 0],
                    "base_duration_sec": 10,
                },
                {
                    "edge_id": "edge_2",
                    "node1": [0, 0],
                    "node2": [2, 0],
                    "base_duration_sec": 20,
                },
            ],
            "obstructions": [
                {
                    "edge_id": "edge_1",
                    "edge": {"from": [1, 0], "to": [2, 0]},
                    "start_time": "2026-06-10T08:30:10Z",
                    "end_time": "2026-06-10T08:30:20Z",
                    "speed_factor": 0.0,
                },
                {
                    "edge_id": "edge_1",
                    "edge": {"from": [1, 0], "to": [2, 0]},
                    "start_time": "2026-06-10T08:30:30Z",
                    "end_time": "2026-06-10T08:30:40Z",
                    "speed_factor": 0.0,
                },
                {
                    "edge_id": "edge_2",
                    "edge": {"from": [0, 0], "to": [2, 0]},
                    "start_time": "2026-06-10T08:30:00Z",
                    "end_time": "2026-06-10T08:32:00Z",
                    "speed_factor": 0.2,
                },
            ],
        }
        self.assert_solve(
            case,
            {
                "total_duration_sec": 60,
                "arrival_time": "2026-06-10T08:31:00Z",
                "path": ["edge_0", "edge_0", "edge_0", "edge_0", "edge_0", "edge_1"],
            },
        )

    def test_pdf_example_4_blocked_at_start(self):
        case = {
            "start_coordinate": [0, 0],
            "end_coordinate": [1, 0],
            "start_time": "2026-06-10T08:30:00Z",
            "nodes": [[0, 0], [1, 0]],
            "edges": [
                {
                    "edge_id": "edge_0",
                    "node1": [0, 0],
                    "node2": [1, 0],
                    "base_duration_sec": 60,
                }
            ],
            "obstructions": [
                {
                    "edge_id": "edge_0",
                    "edge": {"from": [0, 0], "to": [1, 0]},
                    "start_time": "2026-06-10T08:00:00Z",
                    "end_time": "2026-06-10T09:00:00Z",
                    "speed_factor": 0.0,
                }
            ],
        }
        self.assert_solve(
            case,
            {"total_duration_sec": None, "arrival_time": None, "path": []},
        )

    def test_batch_shape(self):
        batch = {
            "case_1": {
                "start_coordinate": [0, 0],
                "end_coordinate": [1, 0],
                "start_time": "2026-06-10T08:30:00Z",
                "nodes": [[0, 0], [1, 0]],
                "edges": [
                    {
                        "edge_id": "edge_0",
                        "node1": [0, 0],
                        "node2": [1, 0],
                        "base_duration_sec": 60,
                    }
                ],
                "obstructions": [],
            },
            "case_2": {
                "start_coordinate": [0, 0],
                "end_coordinate": [1, 0],
                "start_time": "2026-06-10T08:30:00Z",
                "nodes": [[0, 0], [1, 0]],
                "edges": [
                    {
                        "edge_id": "edge_0",
                        "node1": [0, 0],
                        "node2": [1, 0],
                        "base_duration_sec": 60,
                    }
                ],
                "obstructions": [
                    {
                        "edge_id": "edge_0",
                        "edge": {"from": [0, 0], "to": [1, 0]},
                        "start_time": "2026-06-10T08:00:00Z",
                        "end_time": "2026-06-10T09:00:00Z",
                        "speed_factor": 0.0,
                    }
                ],
            },
        }
        expected = {
            "case_1": {
                "total_duration_sec": 60,
                "arrival_time": "2026-06-10T08:31:00Z",
                "path": ["edge_0"],
            },
            "case_2": {"total_duration_sec": None, "arrival_time": None, "path": []},
        }
        self.assertEqual(solve_batch(batch), expected)
        self.assertEqual(json.loads(solve_batch_json(json.dumps(batch))), expected)


if __name__ == "__main__":
    unittest.main()
