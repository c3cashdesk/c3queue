document.querySelectorAll("form#event-filter input[type=checkbox]").forEach((checkbox) => {
    checkbox.addEventListener("change", (event) => {
        event.target.closest("form").submit();
    });
})

const live = document.querySelector("#live")
const offline = document.querySelector(".offline")
setInterval(async () => {
    try {
        const response = await fetch("/live")
        if (!response.ok) throw new Error(response.status)
        live.innerHTML = await response.text()
    } catch {
        offline.hidden = false
        return
    }
    offline.hidden = true
    const title = live.querySelector("[data-title]")
    if (title) document.title = title.dataset.title
}, 60000)
