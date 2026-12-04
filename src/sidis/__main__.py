from sidis.config import guard_test_only_settings
from sidis.logsafe import install

guard_test_only_settings()
install()

from sidis.cli import main  # noqa: E402

main()
