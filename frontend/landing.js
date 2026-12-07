const menu = document.getElementById("mobile-navigation");
menu.addEventListener("click", event => {
    if (event.target.closest("a")) menu.open = false;
});

const tabs = [...document.querySelectorAll("[data-showcase] [role='tab']")];

function selectTab(selected) {
    for (const tab of tabs) {
        const active = tab === selected;
        tab.setAttribute("aria-selected", String(active));
        tab.tabIndex = active ? 0 : -1;
        document.getElementById(tab.getAttribute("aria-controls")).hidden = !active;
    }
}

for (const [index, tab] of tabs.entries()) {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", event => {
        const nextIndex = {
            ArrowLeft: (index + tabs.length - 1) % tabs.length,
            ArrowRight: (index + 1) % tabs.length,
            Home: 0,
            End: tabs.length - 1,
        }[event.key];
        if (nextIndex === undefined) return;
        event.preventDefault();
        const next = tabs[nextIndex];
        selectTab(next);
        next.focus();
    });
}
