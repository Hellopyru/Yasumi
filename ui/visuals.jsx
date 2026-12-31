const { useState, useEffect, useRef } = React;

function AmbientCanvas() {
  const canvasRef = useRef(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas.getContext('2d');
    let animationFrameId;
    let particles = [];
    const numParticles = 60;

    const resize = () => {
      canvas.width = window.innerWidth;
      canvas.height = window.innerHeight;
    };
    window.addEventListener('resize', resize);
    resize();

    class Particle {
      constructor() {
        this.x = Math.random() * canvas.width;
        this.y = Math.random() * canvas.height;
        this.vx = (Math.random() - 0.5) * 0.8;
        this.vy = (Math.random() - 0.5) * 0.8;
        this.radius = Math.random() * 2 + 1;
      }
      update() {
        this.x += this.vx;
        this.y += this.vy;
        if (this.x < 0 || this.x > canvas.width) this.vx *= -1;
        if (this.y < 0 || this.y > canvas.height) this.vy *= -1;
      }
      draw() {
        ctx.beginPath();
        ctx.arc(this.x, this.y, this.radius, 0, Math.PI * 2);
        ctx.fillStyle = 'rgba(238, 42, 123, 0.4)'; // Pink tint
        ctx.fill();
      }
    }

    for (let i = 0; i < numParticles; i++) {
      particles.push(new Particle());
    }

    let mouse = { x: null, y: null };
    const onMouseMove = (e) => {
      mouse.x = e.clientX;
      mouse.y = e.clientY;
    };
    const onMouseLeave = () => {
      mouse.x = null;
      mouse.y = null;
    };
    
    window.addEventListener('mousemove', onMouseMove);
    document.addEventListener('mouseleave', onMouseLeave);

    const render = () => {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      
      for (let i = 0; i < particles.length; i++) {
        particles[i].update();
        particles[i].draw();
        
        // Draw connections between particles and mouse
        if (mouse.x != null && mouse.y != null) {
            const dx = particles[i].x - mouse.x;
            const dy = particles[i].y - mouse.y;
            const dist = Math.sqrt(dx * dx + dy * dy);
            if (dist < 180) {
                ctx.beginPath();
                ctx.moveTo(particles[i].x, particles[i].y);
                ctx.lineTo(mouse.x, mouse.y);
                ctx.strokeStyle = `rgba(0, 199, 183, ${1 - dist/180})`; // Cyan accent
                ctx.lineWidth = 1;
                ctx.stroke();
            }
        }
      }
      animationFrameId = requestAnimationFrame(render);
    };
    render();

    return () => {
      window.removeEventListener('resize', resize);
      window.removeEventListener('mousemove', onMouseMove);
      document.removeEventListener('mouseleave', onMouseLeave);
      cancelAnimationFrame(animationFrameId);
    };
  }, []);

  // Use absolute positioning with zIndex -1 so it sits behind the app but over the base background
  return <canvas ref={canvasRef} style={{ position: 'fixed', top: 0, left: 0, zIndex: -1, pointerEvents: 'none' }} />;
}

function FloatingNeuralHUD() {
  const [dataStreams, setDataStreams] = useState([20, 40, 60, 80, 50, 30, 70]);

  useEffect(() => {
    const interval = setInterval(() => {
      setDataStreams(prev => prev.map(() => Math.floor(Math.random() * 100) + 10));
    }, 700);
    return () => clearInterval(interval);
  }, []);

  return (
    <div style={{
      position: 'fixed',
      bottom: '30px',
      right: '30px',
      background: 'rgba(20, 20, 20, 0.65)',
      backdropFilter: 'blur(12px)',
      WebkitBackdropFilter: 'blur(12px)',
      border: '1px solid rgba(255,255,255,0.1)',
      borderRadius: '16px',
      padding: '16px',
      color: '#fff',
      zIndex: 9998,
      pointerEvents: 'none', // Allow clicking through
      display: 'flex',
      flexDirection: 'column',
      gap: '12px',
      boxShadow: '0 8px 32px rgba(0,0,0,0.4)',
      fontFamily: "'Orbitron', monospace",
      width: '200px',
      transition: 'all 0.3s ease'
    }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <div style={{ fontSize: '11px', color: '#00C7B7', letterSpacing: '1px', fontWeight: 'bold' }}>SYNAPSE LINK</div>
        <div style={{ width: '6px', height: '6px', borderRadius: '50%', background: '#EE2A7B', boxShadow: '0 0 8px #EE2A7B', animation: 'pulse 1.5s infinite' }} />
      </div>
      
      <div style={{ display: 'flex', gap: '6px', height: '40px', alignItems: 'flex-end', justifyContent: 'center' }}>
        {dataStreams.map((val, i) => (
          <div key={i} style={{
            flex: 1,
            background: `linear-gradient(to top, #EE2A7B, #00C7B7)`,
            height: `${val}%`,
            borderRadius: '4px',
            transition: 'height 0.4s cubic-bezier(0.175, 0.885, 0.32, 1.275)'
          }} />
        ))}
      </div>
      <div style={{ fontSize: '10px', color: 'rgba(255,255,255,0.5)', textAlign: 'right', display: 'flex', justifyContent: 'space-between' }}>
        <span>LATENCY</span>
        <span style={{ color: '#fff' }}>{Math.floor(Math.random() * 20 + 10)}ms</span>
      </div>

      <style>
        {`
          @keyframes pulse {
            0% { transform: scale(1); opacity: 1; }
            50% { transform: scale(1.5); opacity: 0.5; }
            100% { transform: scale(1); opacity: 1; }
          }
        `}
      </style>
    </div>
  );
}

function CustomCursor() {
  const [position, setPosition] = useState({ x: 0, y: 0 });
  const [isHovering, setIsHovering] = useState(false);

  useEffect(() => {
    const updatePosition = (e) => {
      setPosition({ x: e.clientX, y: e.clientY });
      
      // Check if hovering over interactive elements
      const target = e.target;
      if (target.tagName.toLowerCase() === 'button' || 
          target.tagName.toLowerCase() === 'a' || 
          target.closest('button') || 
          target.closest('.nav-item')) {
        setIsHovering(true);
      } else {
        setIsHovering(false);
      }
    };
    
    window.addEventListener('mousemove', updatePosition);
    return () => window.removeEventListener('mousemove', updatePosition);
  }, []);

  return (
    <>
      {/* Outer ring */}
      <div style={{
        position: 'fixed',
        top: position.y,
        left: position.x,
        width: '40px',
        height: '40px',
        borderRadius: '50%',
        border: '1px solid rgba(0, 199, 183, 0.5)',
        transform: \`translate(-50%, -50%) scale(\${isHovering ? 1.5 : 1})\`,
        transition: 'transform 0.2s cubic-bezier(0.175, 0.885, 0.32, 1.275)',
        pointerEvents: 'none',
        zIndex: 9999,
        boxSizing: 'border-box'
      }} />
      {/* Inner dot */}
      <div style={{
        position: 'fixed',
        top: position.y,
        left: position.x,
        width: '8px',
        height: '8px',
        borderRadius: '50%',
        background: '#EE2A7B',
        transform: 'translate(-50%, -50%)',
        pointerEvents: 'none',
        zIndex: 9999
      }} />
      
      {/* Hide default cursor in CSS */}
      <style>
        {`
          body { cursor: none; }
          button, a, input, textarea { cursor: none !important; }
        `}
      </style>
    </>
  );
}

function VisualsRoot() {
  return (
    <>
      <AmbientCanvas />
      <FloatingNeuralHUD />
      <CustomCursor />
    </>
  );
}

// Ensure the DOM is fully loaded before mounting React
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => {
    const domNode = document.getElementById('react-visuals-root');
    const root = ReactDOM.createRoot(domNode);
    root.render(<VisualsRoot />);
  });
} else {
  const domNode = document.getElementById('react-visuals-root');
  const root = ReactDOM.createRoot(domNode);
  root.render(<VisualsRoot />);
}
