"""Where a model takes part, and the line it does not cross.

Claude can *recommend*: :mod:`quantx.ai.recommend` asks it for stocks worth a
look, checks each one against measured prices, and writes the shortlist to
``state/recommendations.json``. That is the whole of its reach. Nothing in this
package can add a pick, build an order or touch the journal, and nothing in the
trading cycle imports this package — ``tests/test_recommend.py`` holds both of
those as facts rather than intentions.

The standing rule used to read "no model may sit in the order path". It still
holds, with its meaning made exact: **a model may suggest; a person picks; the
engine sizes, stops and sells by rule.**
"""
