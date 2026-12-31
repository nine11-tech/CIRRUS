"""Run the isolated S03-19 PostgreSQL rehearsal with committed synthetic Attendance rows."""
import json

from scripts.checks.ha_postgresql import rehearse


if __name__ == '__main__':
    print(json.dumps(rehearse(attendance_fixture=True), indent=2))
