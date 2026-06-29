from main import ScheduleConfig


def test_schedule_config_default_4h_cron_hours():
    cfg = ScheduleConfig()
    assert cfg.scan_cron_hours == "0,4,8,12,16,20"
