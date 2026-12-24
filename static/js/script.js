(function () {
  "use strict";

  const state = {
    movies: [],
    theatres: [],
    selectedSeats: new Set(),
    show: null,
    promoCode: "",
  };

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  async function api(url, options) {
    const response = await fetch(url, Object.assign({
      credentials: "same-origin",
      headers: { "Accept": "application/json" },
    }, options || {}));
    let payload = {};
    try {
      payload = await response.json();
    } catch (_) {}
    if (!response.ok) {
      const error = new Error(payload.error || payload.message || "Request failed.");
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  function jsonRequest(url, method, body) {
    return api(url, {
      method,
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify(body || {}),
    });
  }

  function toast(message, type) {
    const container = document.getElementById("toastContainer");
    if (!container) return;
    const item = document.createElement("div");
    item.className = "toast " + (type || "info");
    item.textContent = message;
    container.appendChild(item);
    setTimeout(function () {
      item.classList.add("hide");
      setTimeout(function () { item.remove(); }, 250);
    }, 3600);
  }

  function openModal(title, html) {
    const modal = document.getElementById("globalModal");
    if (!modal) return;
    document.getElementById("globalModalTitle").textContent = title;
    document.getElementById("globalModalBody").innerHTML = html;
    modal.classList.add("open");
  }

  function closeModal() {
    const modal = document.getElementById("globalModal");
    if (modal) modal.classList.remove("open");
  }

  function initGlobal() {
    const citySelect = document.getElementById("globalCitySelect");
    if (citySelect) {
      citySelect.addEventListener("change", async function () {
        try {
          await jsonRequest("/api/city", "POST", { city: citySelect.value });
          location.reload();
        } catch (error) {
          toast(error.message, "error");
        }
      });
    }

    const menuButton = document.getElementById("mobileMenuBtn");
    const navLinks = document.getElementById("navLinks");
    if (menuButton && navLinks) {
      menuButton.addEventListener("click", function () {
        navLinks.classList.toggle("open");
      });
    }

    const logout = document.getElementById("logoutBtn");
    if (logout) {
      logout.addEventListener("click", async function () {
        try {
          await jsonRequest("/api/auth/logout", "POST", {});
          location.href = "/";
        } catch (error) {
          toast(error.message, "error");
        }
      });
    }

    const footerForm = document.getElementById("footerSubscribeForm");
    if (footerForm) {
      footerForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        const email = document.getElementById("footerSubEmail").value.trim();
        try {
          const result = await jsonRequest("/api/notifications/subscribe", "POST", { email });
          toast(result.message || "Subscription requested.", "success");
        } catch (error) {
          toast(error.message, "error");
        }
      });
    }

    const modalClose = document.getElementById("globalModalClose");
    if (modalClose) modalClose.addEventListener("click", closeModal);
    const modal = document.getElementById("globalModal");
    if (modal) {
      modal.addEventListener("click", function (event) {
        if (event.target === modal) closeModal();
      });
    }
  }

  function movieCard(movie) {
    return '<article class="movie-card">' +
      '<div class="poster-wrap">' +
        '<img src="' + escapeHtml(movie.poster_url) + '" alt="' + escapeHtml(movie.title) + '" />' +
        '<div class="poster-badge-top"><span class="rating-pill">★ ' + escapeHtml(movie.rating) + '</span>' +
        '<span class="cert-pill">' + escapeHtml(movie.certificate) + '</span></div>' +
      '</div>' +
      '<div class="movie-body">' +
        '<h3 class="movie-title">' + escapeHtml(movie.title) + '</h3>' +
        '<p class="movie-meta">' + escapeHtml(movie.genre) + ' • ' + escapeHtml(movie.language) + '</p>' +
        '<p class="movie-desc">' + escapeHtml(movie.tagline) + '</p>' +
        '<div class="movie-card-footer"><span>From ₹' + escapeHtml(movie.min_price) + '</span>' +
        '<a class="btn btn-primary btn-sm" href="/movies/' + encodeURIComponent(movie.movie_id) + '">View Shows</a></div>' +
      '</div>' +
    '</article>';
  }

  async function initHomePage() {
    const grid = document.getElementById("nowShowingGrid");
    if (!grid) return;
    try {
      const [moviePayload, theatrePayload] = await Promise.all([
        api("/api/movies"),
        api("/api/theatres"),
      ]);
      state.movies = moviePayload.movies || [];
      state.theatres = theatrePayload.theatres || [];

      const featured = state.movies.find(function (movie) { return movie.featured; }) || state.movies[0];
      if (featured) {
        const heroBg = document.getElementById("heroBg");
        const heroTitle = document.getElementById("heroTitle");
        const heroSynopsis = document.getElementById("heroSynopsis");
        const heroBook = document.getElementById("heroBookBtn");
        if (heroBg) heroBg.src = featured.banner_url || "/static/images/hero_cinema.svg";
        if (heroTitle) heroTitle.textContent = featured.title;
        if (heroSynopsis) heroSynopsis.textContent = featured.synopsis;
        if (heroBook) heroBook.href = "/movies/" + encodeURIComponent(featured.movie_id);
      }

      const filterMovies = function () {
        const query = (document.getElementById("movieSearch").value || "").toLowerCase();
        const genre = document.getElementById("genreFilter").value.toLowerCase();
        const language = document.getElementById("languageFilter").value.toLowerCase();
        const fmt = document.getElementById("formatFilter").value.toLowerCase();
        const filtered = state.movies.filter(function (movie) {
          const haystack = [movie.title, movie.genre, movie.language, movie.director, (movie.cast || []).join(" ")].join(" ").toLowerCase();
          return (movie.status === "now_showing") &&
            (!query || haystack.includes(query)) &&
            (!genre || genre === "all genres" || movie.genre.toLowerCase() === genre) &&
            (!language || language === "all languages" || movie.language.toLowerCase() === language) &&
            (!fmt || fmt === "all formats" || (movie.formats || []).some(function (item) { return item.toLowerCase() === fmt; }));
        });
        grid.innerHTML = filtered.map(movieCard).join("") || '<div class="empty-state">No movies match your filters.</div>';
        document.getElementById("resultCountChip").textContent = filtered.length + " Movies";
      };

      ["movieSearch", "genreFilter", "languageFilter", "formatFilter"].forEach(function (id) {
        const element = document.getElementById(id);
        if (element) element.addEventListener(element.tagName === "INPUT" ? "input" : "change", filterMovies);
      });
      const clear = document.getElementById("clearFiltersBtn");
      if (clear) clear.addEventListener("click", function () {
        document.getElementById("movieSearch").value = "";
        document.getElementById("genreFilter").value = "All Genres";
        document.getElementById("languageFilter").value = "All Languages";
        document.getElementById("formatFilter").value = "All Formats";
        filterMovies();
      });
      filterMovies();

      const coming = state.movies.filter(function (movie) { return movie.status === "coming_soon"; });
      const comingGrid = document.getElementById("comingSoonGrid");
      if (comingGrid) comingGrid.innerHTML = coming.map(movieCard).join("") || '<div class="empty-state">No upcoming releases.</div>';

      const theatreGrid = document.getElementById("theatresGrid");
      if (theatreGrid) {
        theatreGrid.innerHTML = state.theatres.map(function (theatre) {
          return '<article class="theatre-card"><h3>' + escapeHtml(theatre.name) + '</h3>' +
            '<p>' + escapeHtml(theatre.city) + ' • ' + escapeHtml(theatre.address) + '</p>' +
            '<p>' + (theatre.amenities || []).map(escapeHtml).join(" • ") + '</p></article>';
        }).join("");
      }
    } catch (error) {
      grid.innerHTML = '<div class="empty-state">Unable to load movies.</div>';
      toast(error.message, "error");
    }
  }

  async function initAuthPage() {
    const loginTab = document.getElementById("tabLogin");
    const registerTab = document.getElementById("tabRegister");
    const loginForm = document.getElementById("loginForm");
    const registerForm = document.getElementById("registerForm");
    if (!loginForm || !registerForm) return;

    function activate(name) {
      loginTab.classList.toggle("active", name === "login");
      registerTab.classList.toggle("active", name === "register");
      loginForm.classList.toggle("hidden", name !== "login");
      registerForm.classList.toggle("hidden", name !== "register");
    }
    loginTab.addEventListener("click", function () { activate("login"); });
    registerTab.addEventListener("click", function () { activate("register"); });

    const fillCustomer = document.getElementById("fillDemoUser");
    const fillAdmin = document.getElementById("fillDemoAdmin");
    if (fillCustomer) fillCustomer.addEventListener("click", function () {
      document.getElementById("loginEmail").value = "customer@moviemagic.local";
      document.getElementById("loginPassword").value = "Movie@123";
    });
    if (fillAdmin) fillAdmin.addEventListener("click", function () {
      document.getElementById("loginEmail").value = "admin@moviemagic.local";
      document.getElementById("loginPassword").value = "Admin@123";
    });

    loginForm.addEventListener("submit", async function (event) {
      event.preventDefault();
      try {
        await jsonRequest("/api/auth/login", "POST", {
          email: document.getElementById("loginEmail").value,
          password: document.getElementById("loginPassword").value,
        });
        const params = new URLSearchParams(location.search);
        location.href = params.get("next") || "/";
      } catch (error) {
        toast(error.message, "error");
      }
    });

    registerForm.addEventListener("submit", async function (event) {
      event.preventDefault();
      try {
        await jsonRequest("/api/auth/register", "POST", {
          name: document.getElementById("regName").value,
          email: document.getElementById("regEmail").value,
          phone: document.getElementById("regPhone").value,
          city: document.getElementById("regCity").value,
          password: document.getElementById("regPassword").value,
          sns_subscribed: document.getElementById("regSns").checked,
        });
        const params = new URLSearchParams(location.search);
        location.href = params.get("next") || "/";
      } catch (error) {
        toast(error.message, "error");
      }
    });
  }

  async function initMovieDetailPage(movieId) {
    const root = document.getElementById("movieDetailRoot");
    if (!root) return;
    try {
      const payload = await api("/api/movies/" + encodeURIComponent(movieId) + "/shows");
      const theatres = payload.theatres || [];
      const dateTabs = document.getElementById("dateTabs");
      const theatreList = document.getElementById("theatresShowList");
      const cityFilter = document.getElementById("detailCityFilter");
      const formatFilter = document.getElementById("detailFormatFilter");

      function render() {
        const city = cityFilter ? cityFilter.value : "";
        const fmt = formatFilter ? formatFilter.value : "";
        const selectedDate = dateTabs && dateTabs.dataset.selected ? dateTabs.dataset.selected : "";
        let html = "";
        theatres.forEach(function (theatre) {
          const shows = theatre.shows.filter(function (show) {
            return (!city || city === "All Cities" || show.city === city) &&
              (!fmt || fmt === "all" || show.format === fmt) &&
              (!selectedDate || show.show_date === selectedDate);
          });
          if (!shows.length) return;
          html += '<article class="theatre-card"><h3>' + escapeHtml(theatre.theatre_name) + '</h3>' +
            '<p>' + escapeHtml(theatre.city) + ' • ' + escapeHtml(theatre.address) + '</p>' +
            '<div class="show-times">' + shows.map(function (show) {
              return '<a class="show-chip" href="/shows/' + encodeURIComponent(show.show_id) + '/book">' +
                escapeHtml(show.show_time) + ' • ' + escapeHtml(show.format) + '</a>';
            }).join("") + '</div></article>';
        });
        theatreList.innerHTML = html || '<div class="empty-state">No shows match your filters.</div>';
      }

      if (dateTabs) {
        dateTabs.dataset.selected = "";
        dateTabs.innerHTML = '<button class="date-chip active" data-date="">All Dates</button>' +
          (payload.available_dates || []).map(function (date) {
            return '<button class="date-chip" data-date="' + escapeHtml(date) + '">' + escapeHtml(date) + '</button>';
          }).join("");
        dateTabs.addEventListener("click", function (event) {
          const button = event.target.closest("[data-date]");
          if (!button) return;
          dateTabs.dataset.selected = button.dataset.date;
          dateTabs.querySelectorAll(".date-chip").forEach(function (item) { item.classList.toggle("active", item === button); });
          render();
        });
      }
      if (cityFilter) cityFilter.addEventListener("change", render);
      if (formatFilter) formatFilter.addEventListener("change", render);
      render();
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function renderSeatMap(show) {
    const container = document.getElementById("seatMapContainer");
    if (!container) return;
    const booked = new Set(show.booked_seats || []);
    container.innerHTML = (show.seat_layout || []).map(function (row) {
      return '<div class="seat-tier-label">' + escapeHtml(row.tier) + '</div>' +
        '<div class="seat-row"><span class="seat-row-label">' + escapeHtml(row.row) + '</span>' +
        Array.from({ length: row.seats }, function (_, index) {
          const seat = row.row + (index + 1);
          const selected = state.selectedSeats.has(seat);
          const isBooked = booked.has(seat);
          return '<button type="button" class="seat-btn tier-' + escapeHtml(row.tier) +
            (selected ? " selected" : "") + (isBooked ? " booked" : "") +
            '" data-seat="' + seat + '" ' + (isBooked ? "disabled" : "") + '>' + (index + 1) + '</button>';
        }).join("") + '</div>';
    }).join("");
  }

  async function refreshBookingSummary() {
    const selected = Array.from(state.selectedSeats).sort();
    document.getElementById("selectedSeatsText").textContent = selected.length ? selected.join(", ") : "None";
    const confirm = document.getElementById("confirmBookingBtn");
    if (confirm) {
      confirm.disabled = selected.length === 0;
      confirm.textContent = selected.length ? "Confirm Booking" : "Select Seats to Book";
    }
    if (!selected.length) {
      document.getElementById("subtotalAmount").textContent = "₹0";
      document.getElementById("feeAmount").textContent = "₹0";
      document.getElementById("discountAmount").textContent = "-₹0";
      document.getElementById("totalAmount").textContent = "₹0";
      document.getElementById("seatBreakdownList").innerHTML = "";
      return;
    }
    try {
      const result = await jsonRequest("/api/promos/validate", "POST", {
        show_id: state.show.show_id,
        seats: selected,
        promo_code: state.promoCode,
      });
      document.getElementById("subtotalAmount").textContent = "₹" + result.subtotal;
      document.getElementById("feeAmount").textContent = "₹" + result.convenience_fee;
      document.getElementById("discountAmount").textContent = "-₹" + result.discount;
      document.getElementById("totalAmount").textContent = "₹" + result.total_amount;
      document.getElementById("seatBreakdownList").innerHTML = (result.seat_breakdown || []).map(function (item) {
        return '<div class="summary-row"><span>' + escapeHtml(item.seat) + ' • ' + escapeHtml(item.tier) + '</span><strong>₹' + escapeHtml(item.price) + '</strong></div>';
      }).join("");
      document.getElementById("discountRow").classList.toggle("hidden", !result.discount);
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function initBookingPage(showId) {
    const root = document.getElementById("bookingRoot");
    if (!root) return;
    try {
      const payload = await api("/api/shows/" + encodeURIComponent(showId));
      state.show = payload.show;
      state.selectedSeats.clear();
      renderSeatMap(state.show);
      const available = state.show.total_seats - (state.show.booked_seats || []).length;
      document.getElementById("seatsAvailableBadge").textContent = available + " seats available";

      document.getElementById("seatMapContainer").addEventListener("click", function (event) {
        const button = event.target.closest("[data-seat]");
        if (!button || button.disabled) return;
        const seat = button.dataset.seat;
        if (state.selectedSeats.has(seat)) state.selectedSeats.delete(seat);
        else if (state.selectedSeats.size < 8) state.selectedSeats.add(seat);
        else {
          toast("You can select a maximum of 8 seats.", "error");
          return;
        }
        button.classList.toggle("selected", state.selectedSeats.has(seat));
        refreshBookingSummary();
      });

      document.querySelectorAll("[data-promo]").forEach(function (button) {
        button.addEventListener("click", function () {
          document.getElementById("promoCodeInput").value = button.dataset.promo;
          state.promoCode = button.dataset.promo;
          refreshBookingSummary();
        });
      });
      document.getElementById("applyPromoBtn").addEventListener("click", function () {
        state.promoCode = document.getElementById("promoCodeInput").value.trim().toUpperCase();
        refreshBookingSummary();
      });

      const confirm = document.getElementById("confirmBookingBtn");
      if (confirm) confirm.addEventListener("click", async function () {
        try {
          const result = await jsonRequest("/api/bookings", "POST", {
            show_id: showId,
            seats: Array.from(state.selectedSeats),
            promo_code: state.promoCode,
            payment_method: document.getElementById("paymentMethod").value,
          });
          openModal("Booking Confirmed", '<p>' + escapeHtml(result.message) + '</p>' +
            '<p><strong>Booking ID:</strong> ' + escapeHtml(result.booking.booking_id) + '</p>' +
            '<p><strong>Seats:</strong> ' + escapeHtml(result.booking.seats.join(", ")) + '</p>' +
            '<p><strong>Total:</strong> ₹' + escapeHtml(result.booking.total_amount) + '</p>' +
            '<a class="btn btn-primary" href="/bookings">View My E-Tickets</a>');
        } catch (error) {
          toast(error.message, "error");
        }
      });
      refreshBookingSummary();
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function initMyBookingsPage() {
    const list = document.getElementById("bookingsList");
    if (!list) return;
    let bookings = [];
    let filter = "all";
    async function load() {
      try {
        const payload = await api("/api/bookings");
        bookings = payload.bookings || [];
        render();
      } catch (error) {
        list.innerHTML = '<div class="empty-state">' + escapeHtml(error.message) + '</div>';
      }
    }
    function render() {
      const filtered = bookings.filter(function (booking) {
        return filter === "all" || booking.status === filter;
      });
      list.innerHTML = filtered.map(function (booking) {
        return '<article class="ticket-card"><div class="ticket-top"><div><h3>' + escapeHtml(booking.movie_title) + '</h3>' +
          '<p>' + escapeHtml(booking.theatre_name) + ', ' + escapeHtml(booking.city) + '</p></div>' +
          '<span class="chip ' + (booking.status === "CONFIRMED" ? "teal" : "gold") + '">' + escapeHtml(booking.status) + '</span></div>' +
          '<p><strong>Booking:</strong> ' + escapeHtml(booking.booking_id) + '</p>' +
          '<p><strong>Show:</strong> ' + escapeHtml(booking.show_date) + ' • ' + escapeHtml(booking.show_time) + '</p>' +
          '<p><strong>Seats:</strong> ' + escapeHtml((booking.seats || []).join(", ")) + '</p>' +
          '<p><strong>Total:</strong> ₹' + escapeHtml(booking.total_amount) + '</p>' +
          (booking.status === "CONFIRMED" ? '<button class="btn btn-ghost btn-sm cancel-booking" data-id="' + escapeHtml(booking.booking_id) + '">Cancel Booking</button>' : '') +
        '</article>';
      }).join("") || '<div class="empty-state">No bookings found.</div>';
    }
    document.querySelectorAll("[data-booking-tab]").forEach(function (button) {
      button.addEventListener("click", function () {
        filter = button.dataset.bookingTab;
        document.querySelectorAll("[data-booking-tab]").forEach(function (item) { item.classList.toggle("active", item === button); });
        render();
      });
    });
    list.addEventListener("click", async function (event) {
      const button = event.target.closest(".cancel-booking");
      if (!button) return;
      try {
        await jsonRequest("/api/bookings/" + encodeURIComponent(button.dataset.id) + "/cancel", "POST", {});
        toast("Booking cancelled.", "success");
        load();
      } catch (error) {
        toast(error.message, "error");
      }
    });
    load();
  }

  async function initProfilePage() {
    const form = document.getElementById("profileForm");
    if (!form) return;
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      try {
        await jsonRequest("/api/profile", "PUT", {
          name: document.getElementById("profName").value,
          phone: document.getElementById("profPhone").value,
          city: document.getElementById("profCity").value,
          sns_subscribed: document.getElementById("profSns").checked,
        });
        toast("Profile updated.", "success");
      } catch (error) {
        toast(error.message, "error");
      }
    });
  }

  async function initAdminPage() {
    const kpis = document.getElementById("adminKpis");
    if (!kpis) return;
    let overview = {};
    async function load() {
      try {
        overview = await api("/api/admin/overview");
        renderOverview();
      } catch (error) {
        toast(error.message, "error");
      }
    }
    function renderOverview() {
      const stats = overview.stats || {};
      kpis.innerHTML =
        '<div class="kpi-card"><span>Total Revenue</span><strong>₹' + escapeHtml(stats.total_revenue) + '</strong></div>' +
        '<div class="kpi-card"><span>Confirmed Bookings</span><strong>' + escapeHtml(stats.confirmed_bookings) + '</strong></div>' +
        '<div class="kpi-card"><span>Tickets Sold</span><strong>' + escapeHtml(stats.tickets_sold) + '</strong></div>' +
        '<div class="kpi-card"><span>Avg Occupancy</span><strong>' + escapeHtml(stats.avg_occupancy) + '%</strong></div>' +
        '<div class="kpi-card"><span>SNS Alerts Sent</span><strong>' + escapeHtml(stats.notifications_sent) + '</strong></div>';

      document.getElementById("adminMoviesTbody").innerHTML = (overview.movies || []).map(function (movie) {
        return '<tr><td>' + escapeHtml(movie.title) + '</td><td>' + escapeHtml(movie.genre) + ' / ' + escapeHtml(movie.language) + '</td>' +
          '<td>' + escapeHtml(movie.duration_mins) + ' min</td><td>' + escapeHtml(movie.rating) + '</td><td>' + escapeHtml(movie.status) + '</td>' +
          '<td><button class="btn btn-ghost btn-sm edit-movie" data-id="' + escapeHtml(movie.movie_id) + '">Edit</button> ' +
          '<button class="btn btn-ghost btn-sm delete-movie" data-id="' + escapeHtml(movie.movie_id) + '">Delete</button></td></tr>';
      }).join("");

      document.getElementById("adminShowsTbody").innerHTML = (overview.shows || []).map(function (show) {
        return '<tr><td>' + escapeHtml(show.show_id) + '</td><td>' + escapeHtml(show.movie_title) + '</td>' +
          '<td>' + escapeHtml(show.theatre_name) + ' / ' + escapeHtml(show.city) + '</td>' +
          '<td>' + escapeHtml(show.show_date) + ' • ' + escapeHtml(show.show_time) + '</td><td>' + escapeHtml(show.format) + '</td>' +
          '<td>' + escapeHtml(show.occupancy_percent) + '%</td><td><button class="btn btn-ghost btn-sm delete-show" data-id="' + escapeHtml(show.show_id) + '">Delete</button></td></tr>';
      }).join("");

      document.getElementById("adminBookingsTbody").innerHTML = (overview.bookings || []).map(function (booking) {
        return '<tr><td>' + escapeHtml(booking.booking_id) + '</td><td>' + escapeHtml(booking.user_name) + '</td>' +
          '<td>' + escapeHtml(booking.movie_title) + ' / ' + escapeHtml(booking.theatre_name) + '</td>' +
          '<td>' + escapeHtml(booking.show_date) + ' • ' + escapeHtml(booking.show_time) + '</td>' +
          '<td>' + escapeHtml((booking.seats || []).join(", ")) + '</td><td>₹' + escapeHtml(booking.total_amount) + '</td>' +
          '<td>' + escapeHtml(booking.status) + '</td><td>—</td></tr>';
      }).join("");

      document.getElementById("adminNotificationsTbody").innerHTML = (overview.notifications || []).map(function (notification) {
        return '<tr><td>' + escapeHtml(notification.created_at) + '</td><td>' + escapeHtml(notification.event_type) + '</td>' +
          '<td>' + escapeHtml(notification.recipient_email) + '</td><td>' + escapeHtml(notification.subject) + '</td>' +
          '<td>' + escapeHtml(notification.channel) + '</td><td>' + escapeHtml(notification.status) + '</td></tr>';
      }).join("");
    }

    document.querySelectorAll("[data-admin-tab]").forEach(function (button) {
      button.addEventListener("click", function () {
        document.querySelectorAll("[data-admin-tab]").forEach(function (item) { item.classList.toggle("active", item === button); });
        ["movies", "shows", "bookings", "notifications"].forEach(function (name) {
          document.getElementById("adminTab" + name.charAt(0).toUpperCase() + name.slice(1)).classList.toggle("hidden", name !== button.dataset.adminTab);
        });
      });
    });

    document.getElementById("openAddMovieBtn").addEventListener("click", function () {
      openModal("Add Movie", '<form id="addMovieForm">' +
        '<div class="form-group"><label class="form-label">Title</label><input class="input" name="title" required /></div>' +
        '<div class="form-group"><label class="form-label">Genre</label><input class="input" name="genre" value="Drama" /></div>' +
        '<div class="form-group"><label class="form-label">Language</label><input class="input" name="language" value="English" /></div>' +
        '<div class="form-group"><label class="form-label">Formats</label><input class="input" name="formats" value="2D" /></div>' +
        '<button class="btn btn-primary" type="submit">Add Movie</button></form>');
      document.getElementById("addMovieForm").addEventListener("submit", async function (event) {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        try {
          await jsonRequest("/api/admin/movies", "POST", {
            title: data.get("title"), genre: data.get("genre"), language: data.get("language"),
            formats: data.get("formats").split(",").map(function (item) { return item.trim(); }),
          });
          closeModal();
          toast("Movie added.", "success");
          load();
        } catch (error) {
          toast(error.message, "error");
        }
      });
    });

    document.getElementById("openAddShowBtn").addEventListener("click", function () {
      const movieOptions = (overview.movies || []).map(function (movie) {
        return '<option value="' + escapeHtml(movie.movie_id) + '">' + escapeHtml(movie.title) + '</option>';
      }).join("");
      const theatreOptions = (overview.theatres || []).map(function (theatre) {
        return '<option value="' + escapeHtml(theatre.theatre_id) + '">' + escapeHtml(theatre.name) + ' - ' + escapeHtml(theatre.city) + '</option>';
      }).join("");
      openModal("Schedule Show", '<form id="addShowForm">' +
        '<div class="form-group"><label class="form-label">Movie</label><select class="select" name="movie_id">' + movieOptions + '</select></div>' +
        '<div class="form-group"><label class="form-label">Theatre</label><select class="select" name="theatre_id">' + theatreOptions + '</select></div>' +
        '<div class="form-group"><label class="form-label">Date</label><input class="input" type="date" name="show_date" required /></div>' +
        '<div class="form-group"><label class="form-label">Time</label><input class="input" name="show_time" value="07:00 PM" /></div>' +
        '<button class="btn btn-primary" type="submit">Schedule Show</button></form>');
      document.getElementById("addShowForm").addEventListener("submit", async function (event) {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        try {
          await jsonRequest("/api/admin/shows", "POST", {
            movie_id: data.get("movie_id"), theatre_id: data.get("theatre_id"),
            show_date: data.get("show_date"), show_time: data.get("show_time"),
          });
          closeModal();
          toast("Show scheduled.", "success");
          load();
        } catch (error) {
          toast(error.message, "error");
        }
      });
    });

    document.getElementById("adminMoviesTbody").addEventListener("click", async function (event) {
      const edit = event.target.closest(".edit-movie");
      const remove = event.target.closest(".delete-movie");
      if (edit) {
        const movie = (overview.movies || []).find(function (item) { return item.movie_id === edit.dataset.id; });
        openModal("Edit Movie", '<form id="editMovieForm">' +
          '<div class="form-group"><label class="form-label">Title</label><input class="input" name="title" value="' + escapeHtml(movie.title) + '" /></div>' +
          '<button class="btn btn-primary" type="submit">Save</button></form>');
        document.getElementById("editMovieForm").addEventListener("submit", async function (e) {
          e.preventDefault();
          try {
            await jsonRequest("/api/admin/movies/" + encodeURIComponent(movie.movie_id), "PUT", {
              title: new FormData(e.currentTarget).get("title"),
            });
            closeModal();
            toast("Movie updated.", "success");
            load();
          } catch (error) {
            toast(error.message, "error");
          }
        });
      }
      if (remove) {
        try {
          await api("/api/admin/movies/" + encodeURIComponent(remove.dataset.id), { method: "DELETE" });
          toast("Movie deleted.", "success");
          load();
        } catch (error) {
          toast(error.message, "error");
        }
      }
    });

    document.getElementById("adminShowsTbody").addEventListener("click", async function (event) {
      const remove = event.target.closest(".delete-show");
      if (!remove) return;
      try {
        await api("/api/admin/shows/" + encodeURIComponent(remove.dataset.id), { method: "DELETE" });
        toast("Show deleted.", "success");
        load();
      } catch (error) {
        toast(error.message, "error");
      }
    });

    load();
  }

  window.MovieMagic = {
    initGlobal,
    initHomePage,
    initAuthPage,
    initMovieDetailPage,
    initBookingPage,
    initMyBookingsPage,
    initProfilePage,
    initAdminPage,
    openModal,
    closeModal,
    toast,
  };

  document.addEventListener("DOMContentLoaded", initGlobal);
})();
