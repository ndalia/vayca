const header = document.querySelector('[data-header]');
const heroMedia = document.querySelector('[data-parallax]');
const year = document.querySelector('[data-year]');
const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

year.textContent = new Date().getFullYear();

const updatePage = () => {
  header.classList.toggle('is-scrolled', window.scrollY > 24);
  if (!reduceMotion && heroMedia && window.scrollY < window.innerHeight) {
    heroMedia.style.transform = `translateY(${window.scrollY * 0.12}px) scale(1.04)`;
  }
};

updatePage();
window.addEventListener('scroll', updatePage, { passive: true });

if (reduceMotion) {
  document.querySelectorAll('.reveal').forEach((element) => element.classList.add('is-visible'));
} else {
  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add('is-visible');
          observer.unobserve(entry.target);
        }
      });
    },
    { threshold: 0.12 },
  );
  document.querySelectorAll('.reveal').forEach((element) => observer.observe(element));
}
