"""Lets the tests in test_api.py use Django and REST framework. No database is needed."""
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
