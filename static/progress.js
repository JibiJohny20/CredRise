const pts = JSON.parse(document.getElementById("pts").textContent);
const first = document.getElementById("trend");
const labels = pts.map(p => p.as_of);
Chart.defaults.color = "#a2a79f";
Chart.defaults.borderColor = "#ffffff18";
[["score", "Bureau score", "#c4e879"], ["utilisation", "Card utilisation %", "#ff6b35"],
 ["overdue", "Overdue (Rs)", "#d96459"], ["enquiries_6m", "Enquiries in 6 months", "#f3f4ee"]].forEach(([key, title, color], i) => {
  const canvas = i ? first.parentNode.appendChild(document.createElement("canvas")) : first;
  canvas.height = 100;
  new Chart(canvas, {type: "line", data: {labels, datasets: [{label: title, data: pts.map(p => p[key]), borderColor: color, backgroundColor: color}]}});
});
