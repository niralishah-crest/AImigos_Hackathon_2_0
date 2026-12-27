import requests


def fetch():
    return requests.get("https://vendored.example.com/should/not/appear")
