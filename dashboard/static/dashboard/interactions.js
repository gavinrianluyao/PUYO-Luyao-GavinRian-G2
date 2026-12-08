document.addEventListener("DOMContentLoaded", () => {
    const menuToggle = document.querySelector("[data-menu-toggle]");
    const navigation = document.getElementById("primary-navigation");

    if (menuToggle && navigation) {
        const closeMenu = () => {
            menuToggle.setAttribute("aria-expanded", "false");
            navigation.classList.remove("is-open");
        };

        menuToggle.addEventListener("click", () => {
            const isExpanded = menuToggle.getAttribute("aria-expanded") === "true";
            menuToggle.setAttribute("aria-expanded", String(!isExpanded));
            navigation.classList.toggle("is-open", !isExpanded);
        });

        navigation.addEventListener("click", (event) => {
            if (event.target.closest("a")) {
                closeMenu();
            }
        });

        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape") {
                closeMenu();
            }
        });

        document.addEventListener("click", (event) => {
            if (!navigation.contains(event.target) && !menuToggle.contains(event.target)) {
                closeMenu();
            }
        });
    }

    document.addEventListener("click", (event) => {
        const dismissButton = event.target.closest("[data-dismiss]");
        if (dismissButton) {
            dismissButton.closest(".toast")?.remove();
        }
    });
});
