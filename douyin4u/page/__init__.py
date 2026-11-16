# encoding:utf-8

"""Everything that knows what Douyin's chat page looks like.

Kept in one package so a front-end deploy that renames a hook, a class or a
fiber prop is fixed here and nowhere else: the JS evaluated in the page
(scripts.py) and, as the steps after this one move them in, the selectors it
reads and the one module that calls Playwright.
"""
