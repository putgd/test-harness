// Keep the original chat grid and canvas rows. The kiosk replaces the original
// browser window, so give the grid its own viewport at the reported rectangle.
(() => {
  const grid = document.querySelector("main"), body = grid.querySelector("section");
  Object.assign(grid.style, {position: "absolute", left: "120px", top: "114px",
                             width: "1620px", height: "892px"});
  const rect = element => {
    const {x, y, width, height} = element.getBoundingClientRect();
    return [x, y, width, height];
  };
  let seen = 0, clicks = 0, wheels = 0, sending = false;
  let point = null;
  addEventListener("mousemove", e => { point = [e.clientX, e.clientY]; }, {passive: true});
  addEventListener("mousedown", () => clicks++, true);
  body.addEventListener("wheel", () => wheels++, {passive: true});
  const engine = navigator.userAgent.match(/(Firefox|Chrome)\/[0-9.]+/);
  async function tell() {
    if (sending) return;
    sending = true;
    try {
      const state = {
        ready: document.readyState === "complete", size: [innerWidth, innerHeight],
        dpr: devicePixelRatio, focus: document.hasFocus(), seen, clicks, wheels, point,
        browser: engine && engine[0], pane: rect(grid), body: rect(body),
        width: body.clientWidth, y: body.scrollTop, max: body.scrollHeight - body.clientHeight,
        rows: body.querySelectorAll("canvas").length
      };
      await fetch("/state", {method: "POST", body: JSON.stringify(state)});
    } finally {
      sending = false;
    }
  }
  setInterval(tell, 100);
  new EventSource("/commands").onmessage = event => {
    const c = JSON.parse(event.data);
    if (c.id <= seen) return;
    if (c.do === "top") body.scrollTop = c.y;
    else if (c.do === "blank") {
      document.documentElement.style.background = c.on ? "#c219a0" : "";
      document.body.style.opacity = c.on ? "0" : "";
    } else return;
    requestAnimationFrame(() => requestAnimationFrame(() => { seen = c.id; tell(); }));
  };
})();
