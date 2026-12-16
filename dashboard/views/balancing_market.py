"""Balancing Supply page for the Georgia Power Flow Monitor dashboard.

Shows ESCO's seller-side balancing report: how much electricity each seller
category contributed to ESCO's balancing pool, and who buys from it, from January 2022
to the latest month ESCO has published. Volumes only; the page contains no tariffs,
prices or costs.

The page has its own year selector, independent of the Electricity Balance
page, because it covers a different dataset with a different start (2022, not 2021).
"""

import streamlit as st

from demand_by_category import render_demand_by_category_section
from supply_by_category import render_supply_by_category_section

st.title("Balancing Supply")
st.write(
    "Who supplies ESCO's balancing pool: monthly volumes by seller category, "
    "from ESCO's seller-side report."
)

render_supply_by_category_section()
render_demand_by_category_section()