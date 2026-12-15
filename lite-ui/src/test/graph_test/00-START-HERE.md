# 🎨 Graph Visualization Test Suite

Welcome! This folder contains everything you need to experiment with different graph visualization options for SCOPE's multi-agent system topology.

## 📁 What's Here

```
lite-ui/test/graph_test/
├── 00-START-HERE.md                    ← You are here
├── QUICKSTART.md                       ← 5-minute setup guide
├── README.md                           ← Full documentation
├── SUMMARY.txt                         ← Quick reference
├── routes-integration.tsx              ← How to add to your routes
│
├── HardcodedGraphExample.tsx           ← Simple hardcoded graph (7.5 KB)
├── InteractiveGraphTest.tsx            ← Interactive playground (12 KB)
└── index.ts                            ← Exports
```

## ⚡ 3-Minute Quick Start

### Step 1: Edit `src/routes/routes.tsx`
Add this import:
```tsx
import { InteractiveGraphTest } from '@/test/graph_test';
```

Add this route:
```tsx
{
  path: '/test/graph',
  element: <InteractiveGraphTest />
}
```

### Step 2: Run Dev Server
```bash
cd lite-ui
yarn dev
```

### Step 3: Visit Test Page
Open: **http://localhost:3000/test/graph**

**Done!** Now you can:
- 🔄 Switch between 4 layout algorithms
- 📊 Test 3 different graph topologies  
- 🎛️ Toggle labels and tooltips
- 🚀 Experiment without restarting

## 📚 Two Test Files

### 1️⃣ HardcodedGraphExample.tsx
**For:** Simple, quick testing
- Pre-built 10-node graph
- Realistic multi-agent scenario
- Same styling as production
- Just import and render

**Use when:** You want a quick example to drop into a page

```tsx
import { HardcodedGraphExample } from '@/test/graph_test';
<HardcodedGraphExample />
```

### 2️⃣ InteractiveGraphTest.tsx  
**For:** Serious experimentation
- Switch between 4 layout algorithms
- Choose from 3 graph topologies
- Toggle features on/off
- Full control panel

**Use when:** You want to test many options without restarting

```tsx
import { InteractiveGraphTest } from '@/test/graph_test';
<InteractiveGraphTest />
```

## 🔍 What You Can Test

### Layout Algorithms
| Layout | Type | Best For |
|--------|------|----------|
| **dagre** | Hierarchical DAG | Workflows, default in production |
| **d3-force** | Physics simulation | Exploration, organic layouts |
| **grid** | Grid layout | Predictable, organized |
| **circular** | Circle perimeter | Node showcase |

### Graph Topologies
| Topology | Nodes | Use Case |
|----------|-------|----------|
| **simple** | 3 nodes | Minimal test |
| **complex** | 10 nodes | Realistic scenario |
| **circular** | 5 nodes | Coordinator pattern |

### Features
- Node labels (on/off)
- Hover tooltips (on/off)
- Node styling (blue agents, teal tools)
- Edge styles (solid vs dashed)

## 🎯 Common Tasks

### "I want to test a new layout"
1. Open `InteractiveGraphTest.tsx`
2. Add your layout case in `getLayout()`
3. Test immediately via UI buttons

### "My graph looks wrong in production"
1. Create a topology in this test file
2. Render it here to debug
3. Test fixes before deploying

### "Performance is slow"
1. Add 50+ nodes to `COMPLEX_TOPOLOGY`
2. Try different layouts
3. Check Chrome DevTools memory

### "I want to try new colors"
1. Modify `getNodeFill()`, `getEdgeStroke()`
2. Changes update immediately
3. Verify before applying to production

## 🏗️ Architecture

```
Your UI Application
        ↓
    Your Page
        ↓
    Test Component
    (this folder)
        ↓
    GenericGraph
 (src/components/GenericGraph/)
        ↓
    G6 Library
(Graph visualization engine)
```

**Production uses the same path:**
```
Application Details Page
        ↓
    StaticTopology
  (transforms data)
        ↓
    GenericGraph
   (renders with G6)
```

## 📖 Documentation

| File | Purpose |
|------|---------|
| **QUICKSTART.md** | 5-minute setup guide |
| **README.md** | Detailed documentation |
| **SUMMARY.txt** | Quick reference |
| **routes-integration.tsx** | 4 ways to add to routes |
| **HardcodedGraphExample.tsx** | Simple example (ready to use) |
| **InteractiveGraphTest.tsx** | Full playground |

**Start with:** `QUICKSTART.md` → `README.md` → Files

## 🚀 Next Steps

1. ✅ Add route (3 minutes)
2. ✅ Run `yarn dev`
3. ✅ Visit test page
4. ✅ Click buttons to experiment
5. ✅ Document findings
6. ✅ Apply to production

## 💡 Pro Tips

- **Hot reload:** Changes to test files update instantly
- **Multiple tabs:** Open test page in one tab, production in another
- **DevTools:** Use Chrome DevTools to inspect graph structure
- **Copy data:** Export graph data, modify, test variations
- **Performance:** Monitor memory/CPU with large graphs

## 📝 Expected Graph Structure

Both test components use the same `GenericGraphData` format:

```typescript
{
  nodes: [
    {
      id: 'agent-1',
      label: 'Agent 1',
      type: 'agent',  // or 'tool'
      data: { nodeType: 'agent', description: '...' }
    }
  ],
  edges: [
    {
      id: 'e1',
      source: 'agent-1',
      target: 'agent-2',
      data: {
        isToolEdge: false,    // true = agent→tool (dashed)
        conditional: false,   // true = conditional routing
        label: 'optional'
      }
    }
  ]
}
```

## ❓ Troubleshooting

| Issue | Solution |
|-------|----------|
| Import error | Check path in import statement |
| Graph not rendering | Check browser console for errors |
| Layout looks wrong | Try different `rankdir` values |
| Performance issues | Reduce node count, try simpler layout |
| Styling not updating | Ensure hot-reload is active |

## 🎓 Learning Resources

- **G6 Documentation:** https://g6.antv.vision/
- **Dagre Layout:** https://github.com/dagrejs/dagre
- **D3-Force:** https://github.com/d3/d3-force

## ✨ Ready?

Pick your approach:

**Option A: 3-minute start** → Follow "Quick Start" section above

**Option B: Learn first** → Read `QUICKSTART.md`, then start

**Option C: Deep dive** → Read `README.md`, then explore code

---

**Questions?** Check the docs or dive into the code—it's well commented!

**Happy experimenting! 🚀**
