/**
 * Surprise - Interactive Quadtree Circle Reveal Game
 * Inspired by KoalasToTheMax
 */

(function () {
  'use strict';

  const MAX_DEPTH = 6; // 64x64 grid = 4,096 circles at full resolution
  const GRID_RES = 1 << MAX_DEPTH; // 64

  // Audio Context for pop sound
  let audioCtx = null;
  let soundEnabled = true;

  function playPop(depth) {
    if (!soundEnabled) return;
    try {
      if (!audioCtx) {
        audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      }
      if (audioCtx.state === 'suspended') {
        audioCtx.resume();
      }
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.type = 'sine';

      // Pitch rises as circles get smaller
      const baseFreq = 260 + depth * 70;
      osc.frequency.setValueAtTime(baseFreq, audioCtx.currentTime);
      osc.frequency.exponentialRampToValueAtTime(baseFreq * 1.5, audioCtx.currentTime + 0.035);

      gain.gain.setValueAtTime(0.04, audioCtx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + 0.035);

      osc.connect(gain);
      gain.connect(audioCtx.destination);

      osc.start();
      osc.stop(audioCtx.currentTime + 0.04);
    } catch (e) {
      // Audio autoplay policy fallback
    }
  }

  // State
  let canvas, ctx;
  let canvasSize = 512;
  let dpr = window.devicePixelRatio || 1;
  let currentImage = null;
  let imageList = [];
  let currentImageIndex = -1;
  let integralR, integralG, integralB;
  let satWidth = 0, satHeight = 0;

  let rootNode = null;
  let isAnimating = false;
  let lastPointerX = null;
  let lastPointerY = null;
  let totalSplits = 0;
  let maxPossibleLeaves = 1 << (MAX_DEPTH * 2); // 4096
  let completed = false;

  // DOM elements
  const loader = document.getElementById('loader');
  const hint = document.getElementById('hint');
  const completionBanner = document.getElementById('completion-banner');
  const btnShuffle = document.getElementById('btn-shuffle');
  const btnBannerNext = document.getElementById('btn-banner-next');
  const btnSound = document.getElementById('btn-sound');

  // Node Constructor
  function Node(gx, gy, gsize, depth) {
    this.gx = gx; // Grid X [0..GRID_RES]
    this.gy = gy; // Grid Y [0..GRID_RES]
    this.gsize = gsize; // Grid size [1..GRID_RES]
    this.depth = depth;

    this.children = null;
    this.isSplit = false;

    // Radius in canvas pixels
    this.targetRadius = 0;
    this.currentRadius = 0;
    this.color = '#000000';

    this.updateBounds();
  }

  Node.prototype.updateBounds = function () {
    const scale = canvasSize / GRID_RES;
    this.cx = (this.gx + this.gsize / 2) * scale;
    this.cy = (this.gy + this.gsize / 2) * scale;
    this.targetRadius = (this.gsize / 2) * scale;
  };

  Node.prototype.split = function () {
    if (this.isSplit || this.depth >= MAX_DEPTH) return false;

    const nextSize = this.gsize / 2;
    const nextDepth = this.depth + 1;

    this.children = [
      new Node(this.gx, this.gy, nextSize, nextDepth),
      new Node(this.gx + nextSize, this.gy, nextSize, nextDepth),
      new Node(this.gx, this.gy + nextSize, nextSize, nextDepth),
      new Node(this.gx + nextSize, this.gy + nextSize, nextSize, nextDepth)
    ];

    for (let i = 0; i < 4; i++) {
      const child = this.children[i];
      child.color = sampleColor(child.gx, child.gy, child.gsize);
      child.currentRadius = 0; // Starts from 0 for smooth expansion
    }

    this.isSplit = true;
    totalSplits++;
    playPop(this.depth);

    return true;
  };

  // Sample average RGB from Summed Area Table in O(1) time
  function sampleColor(gx, gy, gsize) {
    if (!integralR || satWidth === 0) return '#ffffff';

    const x1 = Math.floor((gx / GRID_RES) * (satWidth - 1));
    const y1 = Math.floor((gy / GRID_RES) * (satHeight - 1));
    const x2 = Math.min(satWidth - 1, Math.floor(((gx + gsize) / GRID_RES) * satWidth) - 1);
    const y2 = Math.min(satHeight - 1, Math.floor(((gy + gsize) / GRID_RES) * satHeight) - 1);

    const count = (x2 - x1 + 1) * (y2 - y1 + 1);
    if (count <= 0) return '#000000';

    function getSum(sat, px1, py1, px2, py2) {
      let sum = sat[py2 * satWidth + px2];
      if (px1 > 0) sum -= sat[py2 * satWidth + (px1 - 1)];
      if (py1 > 0) sum -= sat[(py1 - 1) * satWidth + px2];
      if (px1 > 0 && py1 > 0) sum += sat[(py1 - 1) * satWidth + (px1 - 1)];
      return sum;
    }

    const r = Math.round(getSum(integralR, x1, y1, x2, y2) / count);
    const g = Math.round(getSum(integralG, x1, y1, x2, y2) / count);
    const b = Math.round(getSum(integralB, x1, y1, x2, y2) / count);

    return `rgb(${r},${g},${b})`;
  }

  // Build Summed-Area Tables from Image
  function processImageData(img) {
    const offCanvas = document.createElement('canvas');
    const dim = 256; // Standardized sampling resolution
    offCanvas.width = dim;
    offCanvas.height = dim;
    const offCtx = offCanvas.getContext('2d');

    // Square crop / center fit
    const minSide = Math.min(img.width, img.height);
    const sx = (img.width - minSide) / 2;
    const sy = (img.height - minSide) / 2;
    offCtx.drawImage(img, sx, sy, minSide, minSide, 0, 0, dim, dim);

    const imgData = offCtx.getImageData(0, 0, dim, dim).data;
    satWidth = dim;
    satHeight = dim;
    const totalPixels = dim * dim;

    integralR = new Float64Array(totalPixels);
    integralG = new Float64Array(totalPixels);
    integralB = new Float64Array(totalPixels);

    for (let y = 0; y < dim; y++) {
      let rowR = 0, rowG = 0, rowB = 0;
      for (let x = 0; x < dim; x++) {
        const idx = (y * dim + x) * 4;
        rowR += imgData[idx];
        rowG += imgData[idx + 1];
        rowB += imgData[idx + 2];

        const satIdx = y * dim + x;
        const prevRowR = y > 0 ? integralR[(y - 1) * dim + x] : 0;
        const prevRowG = y > 0 ? integralG[(y - 1) * dim + x] : 0;
        const prevRowB = y > 0 ? integralB[(y - 1) * dim + x] : 0;

        integralR[satIdx] = rowR + prevRowR;
        integralG[satIdx] = rowG + prevRowG;
        integralB[satIdx] = rowB + prevRowB;
      }
    }
  }

  // Resize canvas to fit viewport perfectly
  function resizeCanvas() {
    const minWin = Math.min(window.innerWidth * 0.92, window.innerHeight * 0.78);
    canvasSize = Math.max(260, Math.min(Math.floor(minWin), 620));

    dpr = window.devicePixelRatio || 1;
    canvas.width = canvasSize * dpr;
    canvas.height = canvasSize * dpr;
    canvas.style.width = canvasSize + 'px';
    canvas.style.height = canvasSize + 'px';

    ctx.scale(dpr, dpr);

    if (rootNode) {
      updateTreeCoordinates(rootNode);
      requestRender();
    }
  }

  function updateTreeCoordinates(node) {
    node.updateBounds();
    if (node.isSplit && node.children) {
      for (let i = 0; i < 4; i++) {
        updateTreeCoordinates(node.children[i]);
      }
    }
  }

  // Point to segment distance for smooth sweep splitting
  function distToSegment(px, py, x1, y1, x2, y2) {
    const l2 = (x2 - x1) * (x2 - x1) + (y2 - y1) * (y2 - y1);
    if (l2 === 0) return Math.hypot(px - x1, py - y1);
    let t = ((px - x1) * (x2 - x1) + (py - y1) * (y2 - y1)) / l2;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(px - (x1 + t * (x2 - x1)), py - (y1 + t * (y2 - y1)));
  }

  // Hit test & recursive split
  function checkHit(node, x1, y1, x2, y2) {
    if (!node.isSplit) {
      if (node.depth >= MAX_DEPTH) return;
      const d = distToSegment(node.cx, node.cy, x1, y1, x2, y2);
      if (d <= node.targetRadius) {
        if (node.split()) {
          requestRender();
          checkCompletion();
        }
      }
    } else if (node.children) {
      for (let i = 0; i < 4; i++) {
        checkHit(node.children[i], x1, y1, x2, y2);
      }
    }
  }

  function checkCompletion() {
    if (completed) return;
    // When roughly 75% of depth 5/6 nodes are split, show banner
    if (totalSplits > 650) {
      completed = true;
      if (completionBanner) {
        completionBanner.classList.add('show');
      }
      if (hint) {
        hint.style.opacity = '0';
      }
    }
  }

  // Animation & Rendering loop
  let renderRequested = false;

  function requestRender() {
    if (!renderRequested) {
      renderRequested = true;
      requestAnimationFrame(render);
    }
  }

  function render() {
    renderRequested = false;
    ctx.clearRect(0, 0, canvasSize, canvasSize);

    // Subtle background circle frame
    ctx.fillStyle = '#0f0f14';
    ctx.beginPath();
    ctx.arc(canvasSize / 2, canvasSize / 2, canvasSize / 2, 0, Math.PI * 2);
    ctx.fill();

    let stillAnimating = false;

    function drawNode(node) {
      if (!node.isSplit) {
        // Animate radius expansion
        if (Math.abs(node.targetRadius - node.currentRadius) > 0.3) {
          node.currentRadius += (node.targetRadius - node.currentRadius) * 0.28;
          stillAnimating = true;
        } else {
          node.currentRadius = node.targetRadius;
        }

        if (node.currentRadius > 0.2) {
          ctx.fillStyle = node.color;
          ctx.beginPath();
          ctx.arc(node.cx, node.cy, node.currentRadius, 0, Math.PI * 2);
          ctx.fill();

          // Tactile separation for larger circles
          if (node.depth <= 3 && node.currentRadius > 10) {
            ctx.strokeStyle = 'rgba(255, 255, 255, 0.12)';
            ctx.lineWidth = 1;
            ctx.stroke();
          }
        }
      } else if (node.children) {
        for (let i = 0; i < 4; i++) {
          drawNode(node.children[i]);
        }
      }
    }

    if (rootNode) {
      drawNode(rootNode);
    }

    // Outer subtle boundary ring
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.15)';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.arc(canvasSize / 2, canvasSize / 2, canvasSize / 2 - 1, 0, Math.PI * 2);
    ctx.stroke();

    if (stillAnimating) {
      requestRender();
    }
  }

  // Pointer Interaction
  function handlePointerMove(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;

    if (x < -20 || x > canvasSize + 20 || y < -20 || y > canvasSize + 20) {
      lastPointerX = null;
      lastPointerY = null;
      return;
    }

    const prevX = lastPointerX !== null ? lastPointerX : x;
    const prevY = lastPointerY !== null ? lastPointerY : y;

    if (rootNode) {
      checkHit(rootNode, prevX, prevY, x, y);
    }

    lastPointerX = x;
    lastPointerY = y;
  }

  // Fetch images list (automatically scans images in /surprise/images/)
  async function loadImagesList() {
    try {
      const res = await fetch('/surprise/api/images', { cache: 'no-store' });
      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data) && data.length > 0) {
          return data;
        }
      }
    } catch (e) {
      console.warn('API fetch failed, falling back to images.json', e);
    }

    try {
      const res = await fetch('/surprise/images/images.json', { cache: 'no-store' });
      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data) && data.length > 0) {
          return data;
        }
      }
    } catch (e) {
      console.warn('images.json fetch failed', e);
    }

    return ['/surprise/images/afterclass-logo.png'];
  }

  // Start new round with a random image
  async function initRound(nextImageIndex = null) {
    let loaderTimer = setTimeout(() => {
      if (loader) {
        loader.style.opacity = '1';
        loader.style.pointerEvents = 'auto';
      }
    }, 200);

    if (completionBanner) {
      completionBanner.classList.remove('show');
    }
    if (hint) {
      hint.style.opacity = '1';
    }

    completed = false;
    totalSplits = 0;

    if (imageList.length === 0) {
      imageList = await loadImagesList();
    }

    // Pick random image (prefer different than current if multiple exist)
    if (nextImageIndex !== null) {
      currentImageIndex = nextImageIndex;
    } else if (imageList.length > 1) {
      let rand;
      do {
        rand = Math.floor(Math.random() * imageList.length);
      } while (rand === currentImageIndex && imageList.length > 1);
      currentImageIndex = rand;
    } else {
      currentImageIndex = 0;
    }

    const imgUrl = imageList[currentImageIndex];

    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = function () {
      clearTimeout(loaderTimer);
      if (loader) {
        loader.style.opacity = '0';
        loader.style.pointerEvents = 'none';
      }

      currentImage = img;
      processImageData(img);

      // Create Root Circle
      rootNode = new Node(0, 0, GRID_RES, 0);
      rootNode.color = sampleColor(0, 0, GRID_RES);
      rootNode.currentRadius = rootNode.targetRadius;

      resizeCanvas();
      requestRender();
    };

    img.onerror = function () {
      clearTimeout(loaderTimer);
      console.error('Failed to load surprise image:', imgUrl);
      if (loader) {
        loader.style.opacity = '1';
        loader.innerHTML = '<div class="loader-text">Failed to load photo. Tap Next Surprise.</div>';
      }
    };

    img.src = imgUrl;
  }

  // Events setup
  function setupEvents() {
    window.addEventListener('resize', resizeCanvas);

    // Mouse
    canvas.addEventListener('mousemove', (e) => {
      handlePointerMove(e.clientX, e.clientY);
    });

    canvas.addEventListener('mouseleave', () => {
      lastPointerX = null;
      lastPointerY = null;
    });

    // Touch
    canvas.addEventListener('touchstart', (e) => {
      if (e.touches.length > 0) {
        const t = e.touches[0];
        lastPointerX = t.clientX - canvas.getBoundingClientRect().left;
        lastPointerY = t.clientY - canvas.getBoundingClientRect().top;
        handlePointerMove(t.clientX, t.clientY);
      }
    }, { passive: true });

    canvas.addEventListener('touchmove', (e) => {
      if (e.touches.length > 0) {
        const t = e.touches[0];
        handlePointerMove(t.clientX, t.clientY);
      }
    }, { passive: true });

    canvas.addEventListener('touchend', () => {
      lastPointerX = null;
      lastPointerY = null;
    });

    // Controls
    btnShuffle.addEventListener('click', () => {
      initRound();
    });

    btnBannerNext.addEventListener('click', () => {
      initRound();
    });

    btnSound.addEventListener('click', () => {
      soundEnabled = !soundEnabled;
      btnSound.textContent = soundEnabled ? 'Sound: On' : 'Sound: Off';
    });
  }

  // Initialize
  window.addEventListener('DOMContentLoaded', () => {
    canvas = document.getElementById('game-canvas');
    ctx = canvas.getContext('2d');
    resizeCanvas();
    setupEvents();
    initRound();
  });
})();
