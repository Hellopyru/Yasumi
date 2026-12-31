(function() {
  let clickCount = 0;
  let clickTimer = null;

  document.addEventListener('DOMContentLoaded', () => {
    const icon = document.querySelector('.monogram');
    if (icon) {
      icon.style.cursor = 'pointer';
      icon.addEventListener('click', () => {
        clickCount++;
        clearTimeout(clickTimer);
        
        if (clickCount >= 5) {
          clickCount = 0;
          startGame();
        } else {
          clickTimer = setTimeout(() => {
            clickCount = 0;
          }, 400); // 400ms threshold between clicks
        }
      });
    }
  });

  function startGame() {
    if (document.getElementById('yasumi-minigame')) return;

    const overlay = document.createElement('div');
    overlay.id = 'yasumi-minigame';
    Object.assign(overlay.style, {
      position: 'fixed', top: '0', left: '0', width: '100vw', height: '100vh',
      backgroundColor: 'rgba(0, 0, 0, 0.95)', zIndex: '99999',
      display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center',
      fontFamily: "'Orbitron', monospace", color: 'var(--accent, #00FFCC)',
      backdropFilter: 'blur(10px)'
    });

    const header = document.createElement('div');
    Object.assign(header.style, {
      width: '100%', maxWidth: '400px', display: 'flex', justifyContent: 'space-between',
      padding: '10px 0', boxSizing: 'border-box', fontSize: '24px', fontWeight: 'bold'
    });

    const scoreEl = document.createElement('div');
    scoreEl.innerText = 'SCORE: 0';

    const closeBtn = document.createElement('div');
    closeBtn.innerText = 'X';
    Object.assign(closeBtn.style, {
      cursor: 'pointer', fontWeight: 'bold', fontSize: '28px', color: '#ff4444',
      padding: '0 10px'
    });

    header.appendChild(scoreEl);
    header.appendChild(closeBtn);

    const canvas = document.createElement('canvas');
    canvas.width = 400;
    canvas.height = 400;
    Object.assign(canvas.style, {
      border: '3px solid var(--accent, #00FFCC)',
      backgroundColor: '#111',
      boxShadow: '0 0 30px rgba(0, 255, 204, 0.2)',
      borderRadius: '8px'
    });
    
    const instructions = document.createElement('div');
    instructions.innerText = 'Use Arrow Keys to Move';
    Object.assign(instructions.style, {
      marginTop: '15px', fontSize: '14px', color: '#888'
    });

    overlay.appendChild(header);
    overlay.appendChild(canvas);
    overlay.appendChild(instructions);
    document.body.appendChild(overlay);

    // Snake game logic
    const ctx = canvas.getContext('2d');
    const box = 20;
    let snake = [];
    snake[0] = { x: 9 * box, y: 10 * box };
    
    let food = {
      x: Math.floor(Math.random() * 19 + 1) * box,
      y: Math.floor(Math.random() * 19 + 1) * box
    };

    let score = 0;
    let d = "RIGHT"; // Start moving right
    let gameLoop;
    let isGameOver = false;

    const keydownHandler = (event) => {
      // Prevent default scrolling for arrow keys
      if([37, 38, 39, 40].includes(event.keyCode)) {
        event.preventDefault();
      }
      if(event.keyCode == 37 && d != "RIGHT") d = "LEFT";
      else if(event.keyCode == 38 && d != "DOWN") d = "UP";
      else if(event.keyCode == 39 && d != "LEFT") d = "RIGHT";
      else if(event.keyCode == 40 && d != "UP") d = "DOWN";
    };
    document.addEventListener("keydown", keydownHandler, {passive: false});

    function collision(head, array) {
      for(let i = 0; i < array.length; i++){
        if(head.x == array[i].x && head.y == array[i].y) return true;
      }
      return false;
    }

    function draw() {
      if(isGameOver) return;
      
      ctx.fillStyle = "#111";
      ctx.fillRect(0, 0, canvas.width, canvas.height);

      for(let i = 0; i < snake.length; i++) {
        ctx.fillStyle = (i == 0) ? "var(--accent, #00FFCC)" : "#ddd";
        
        ctx.beginPath();
        ctx.roundRect(snake[i].x, snake[i].y, box, box, 4);
        ctx.fill();
        
        ctx.strokeStyle = "#111";
        ctx.stroke();
      }

      ctx.fillStyle = "#ff4444";
      ctx.beginPath();
      ctx.roundRect(food.x, food.y, box, box, 6);
      ctx.fill();

      let snakeX = snake[0].x;
      let snakeY = snake[0].y;

      if(d == "LEFT") snakeX -= box;
      if(d == "UP") snakeY -= box;
      if(d == "RIGHT") snakeX += box;
      if(d == "DOWN") snakeY += box;

      if(snakeX == food.x && snakeY == food.y) {
        score++;
        scoreEl.innerText = 'SCORE: ' + (score * 10);
        
        let newFoodPos;
        let valid = false;
        while(!valid) {
            newFoodPos = {
              x: Math.floor(Math.random() * (canvas.width/box)) * box,
              y: Math.floor(Math.random() * (canvas.height/box)) * box
            };
            valid = !collision(newFoodPos, snake) && (newFoodPos.x !== snakeX || newFoodPos.y !== snakeY);
        }
        food = newFoodPos;
      } else {
        snake.pop();
      }

      let newHead = { x: snakeX, y: snakeY };

      if(snakeX < 0 || snakeX >= canvas.width || snakeY < 0 || snakeY >= canvas.height || collision(newHead, snake)) {
        clearInterval(gameLoop);
        isGameOver = true;
        ctx.fillStyle = "rgba(0,0,0,0.7)";
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        
        ctx.fillStyle = "white";
        ctx.textAlign = "center";
        
        ctx.font = "bold 36px Orbitron";
        ctx.fillText("GAME OVER", canvas.width/2, canvas.height/2 - 20);
        
        ctx.font = "20px Orbitron";
        ctx.fillStyle = "var(--accent, #00FFCC)";
        ctx.fillText("SCORE: " + (score * 10), canvas.width/2, canvas.height/2 + 30);
      }

      snake.unshift(newHead);
    }

    gameLoop = setInterval(draw, 100);

    closeBtn.addEventListener('click', () => {
      clearInterval(gameLoop);
      document.removeEventListener("keydown", keydownHandler);
      overlay.remove();
    });
  }
})();
