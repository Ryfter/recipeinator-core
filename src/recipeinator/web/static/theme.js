// Small touches: mark where you are, and hide list columns that have nothing in them.
(function () {
  var path = location.pathname;
  document.querySelectorAll("header.topbar nav a").forEach(function (link) {
    var to = link.getAttribute("href");
    if (to === path || (to !== "/" && path.indexOf(to + "/") === 0)) link.setAttribute("aria-current", "page");
  });

  function trim() {
    var table = document.querySelector("#recipe-table table");
    if (!table || !table.tBodies[0] || !table.tBodies[0].rows.length) return;
    var rows = Array.prototype.slice.call(table.tBodies[0].rows);
    var heads = table.tHead.rows[0].cells;
    for (var i = 2; i < heads.length; i++) {
      var empty = rows.every(function (row) { return !row.cells[i] || !row.cells[i].textContent.trim(); });
      heads[i].classList.toggle("is-empty-column", empty);
      rows.forEach(function (row) { if (row.cells[i]) row.cells[i].classList.toggle("is-empty-column", empty); });
    }
  }
  trim();
  document.addEventListener("htmx:afterSwap", trim);
})();
