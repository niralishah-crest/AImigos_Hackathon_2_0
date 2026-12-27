# Test helpers are ignored by the parser.
import requests


def call():
    return requests.get("https://example.invalid/ignored/endpoint")
