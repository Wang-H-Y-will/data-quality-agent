export function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

export function showNotice(node, message = "", tone = "info") {
    node.dataset.tone = tone;
    node.textContent = message;
    node.hidden = !message;
}
