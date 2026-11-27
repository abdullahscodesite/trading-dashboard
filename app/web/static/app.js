// Hover read-out for the line charts: a vertical line and a small box with the values on that day.
document.querySelectorAll("figure.chart").forEach(function (fig) {
  var svg = fig.querySelector("svg"), tip = fig.querySelector(".tip"), raw = fig.querySelector("script");
  if (!svg || !tip || !raw) return;
  var data = JSON.parse(raw.textContent), cross = svg.querySelector(".cross");
  function fmt(v) {
    if (v === null || isNaN(v)) return "n/a";
    var digits = Math.abs(v) >= 1000 ? 0 : 2;
    if (data.suffix) return v.toLocaleString("en-GB", { maximumFractionDigits: 1 }) + data.suffix;
    return data.prefix + v.toLocaleString("en-GB", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }
  svg.addEventListener("mousemove", function (e) {
    var box = svg.getBoundingClientRect(), scale = data.width / box.width;
    var x = (e.clientX - box.left) * scale, plot = data.width - data.left - data.right;
    var i = Math.round((x - data.left) / plot * (data.dates.length - 1));
    if (i < 0 || i >= data.dates.length) { tip.hidden = true; cross.style.opacity = 0; return; }
    var cx = data.left + plot * i / (data.dates.length - 1);
    cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.style.opacity = 1;
    tip.innerHTML = "<b>" + data.dates[i] + "</b>" + data.series.map(function (s) {
      return '<div><i style="background:' + s.color + '"></i>' + s.name + " <b>" + fmt(s.values[i]) + "</b></div>";
    }).join("");
    tip.hidden = false;
    var left = cx / scale + 14;
    if (left + tip.offsetWidth > box.width) left = cx / scale - tip.offsetWidth - 14;
    tip.style.left = left + "px";
    tip.style.top = Math.max(0, e.clientY - box.top - 20) + "px";
  });
  svg.addEventListener("mouseleave", function () { tip.hidden = true; cross.style.opacity = 0; });
});
