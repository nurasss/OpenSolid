import { useEffect, useRef } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import type { MeshPayload } from '../lib/types';

interface Viewport3DProps {
  label: string;
  mesh?: MeshPayload | null;
  selectedFaceRef: string | null;
  /** Only drawn, paler than a selected face. */
  hintFaceRef: string | null;
  onSelectFace: (canonical: string) => void;
  sectionEnabled: boolean;
  sectionZ: number;
  highlightError: boolean;
}

export function Viewport3D({
  mesh,
  selectedFaceRef,
  hintFaceRef,
  onSelectFace,
  sectionEnabled,
  sectionZ,
  highlightError,
  label,
}: Viewport3DProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const sceneRef = useRef<THREE.Scene | null>(null);
  const modelGroupRef = useRef<THREE.Group | null>(null);
  const rendererRef = useRef<THREE.WebGLRenderer | null>(null);
  const cameraRef = useRef<THREE.PerspectiveCamera | null>(null);
  const controlsRef = useRef<OrbitControls | null>(null);
  const clipPlaneRef = useRef<THREE.Plane>(new THREE.Plane(new THREE.Vector3(0, 0, -1), 10));
  const faceMetaRef = useRef<{ faceGroups: MeshPayload['faceGroups'] }>({ faceGroups: [] });

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const scene = new THREE.Scene();
    scene.background = new THREE.Color('#eef1f6');
    sceneRef.current = scene;

    const camera = new THREE.PerspectiveCamera(40, el.clientWidth / Math.max(1, el.clientHeight), 0.5, 5000);
    camera.position.set(130, -110, 95);
    camera.up.set(0, 0, 1);
    cameraRef.current = camera;

    let renderer: THREE.WebGLRenderer | null = null;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.setSize(el.clientWidth || 640, el.clientHeight || 420);
      renderer.localClippingEnabled = true;
      el.appendChild(renderer.domElement);
      rendererRef.current = renderer;
    } catch {
      // Fallback gracefully in environments without WebGL (e.g. jsdom unit tests)
      return;
    }

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.target.set(50, 25, 5);
    controls.update();
    controlsRef.current = controls;

    // Industrial drafting lighting
    scene.add(new THREE.AmbientLight(0xffffff, 0.72));
    const key = new THREE.DirectionalLight(0xffffff, 0.85);
    key.position.set(140, -120, 200);
    scene.add(key);
    const fill = new THREE.DirectionalLight(0xd9e6ff, 0.45);
    fill.position.set(-120, 100, 60);
    scene.add(fill);

    // Subtle XY datum grid (rotated to XY plane since Z is up)
    const grid = new THREE.GridHelper(240, 24, 0xb6c1d1, 0xd4dce7);
    grid.rotation.x = Math.PI / 2;
    grid.position.set(50, 25, -0.05);
    scene.add(grid);

    const axes = new THREE.AxesHelper(35);
    scene.add(axes);

    const modelGroup = new THREE.Group();
    scene.add(modelGroup);
    modelGroupRef.current = modelGroup;

    // Click raycasting for planar face selection (SLD-F08)
    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    // A click selects, turning the model does not: the pointer has to stay where it was pressed
    let pressed: { x: number; y: number; id: number } | null = null;
    const onPointerDown = (ev: PointerEvent) => {
      pressed = ev.button === 0 ? { x: ev.clientX, y: ev.clientY, id: ev.pointerId } : null;
    };
    const onPointerUp = (ev: PointerEvent) => {
      const start = pressed;
      pressed = null;
      if (!start || start.id !== ev.pointerId || Math.hypot(ev.clientX - start.x, ev.clientY - start.y) > 4) return;
      if (!renderer || !cameraRef.current || !modelGroupRef.current) return;
      const rect = renderer.domElement.getBoundingClientRect();
      pointer.x = ((ev.clientX - rect.left) / rect.width) * 2 - 1;
      pointer.y = -((ev.clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointer, cameraRef.current);
      const hits = raycaster.intersectObjects(modelGroupRef.current.children, false);
      const meshHit = hits.find((h) => h.object instanceof THREE.Mesh && h.faceIndex != null);
      if (meshHit && meshHit.faceIndex != null) {
        const triStart = meshHit.faceIndex * 3;
        const grp = faceMetaRef.current.faceGroups.find(
          (g) => triStart >= g.startIndex && triStart < g.startIndex + g.count,
        );
        if (grp) onSelectFace(grp.topoRef);
      }
    };
    renderer.domElement.addEventListener('pointerdown', onPointerDown);
    renderer.domElement.addEventListener('pointerup', onPointerUp);

    const onResize = () => {
      if (!renderer || !el) return;
      const w = el.clientWidth || 640;
      const h = el.clientHeight || 420;
      camera.aspect = w / Math.max(1, h);
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    };
    const ro = new ResizeObserver(onResize);
    ro.observe(el);

    let rafId = 0;
    const animate = () => {
      rafId = requestAnimationFrame(animate);
      controls.update();
      renderer?.render(scene, camera);
    };
    animate();

    return () => {
      cancelAnimationFrame(rafId);
      ro.disconnect();
      renderer?.domElement.removeEventListener('pointerdown', onPointerDown);
      renderer?.domElement.removeEventListener('pointerup', onPointerUp);
      controls.dispose();
      renderer?.dispose();
      if (renderer?.domElement.parentNode === el) {
        el.removeChild(renderer.domElement);
      }
    };
  }, [onSelectFace]);

  useEffect(() => {
    const group = modelGroupRef.current;
    if (!group) return;
    while (group.children.length > 0) {
      const child = group.children.pop()!;
      if (child instanceof THREE.Mesh || child instanceof THREE.LineSegments) {
        child.geometry.dispose();
        if (Array.isArray(child.material)) {
          child.material.forEach((m) => m.dispose());
        } else {
          child.material.dispose();
        }
      }
    }

    if (!mesh || mesh.vertices.length === 0) return;
    faceMetaRef.current = { faceGroups: mesh.faceGroups };

    const geom = new THREE.BufferGeometry();
    geom.setAttribute('position', new THREE.Float32BufferAttribute(mesh.vertices, 3));
    geom.setAttribute('normal', new THREE.Float32BufferAttribute(mesh.normals, 3));
    geom.setIndex(mesh.indices);

    clipPlaneRef.current.constant = sectionZ;
    const clipPlanes = sectionEnabled ? [clipPlaneRef.current] : [];

    // Highlight selected face with distinct cobalt material via per-face groups
    const baseColor = highlightError ? 0xd97779 : 0xcbd5e4;
    const baseMat = new THREE.MeshStandardMaterial({
      color: baseColor,
      metalness: 0.25,
      roughness: 0.45,
      side: THREE.DoubleSide,
      clippingPlanes: clipPlanes,
    });
    const selMat = new THREE.MeshStandardMaterial({
      color: 0x1456b8,
      metalness: 0.2,
      roughness: 0.35,
      side: THREE.DoubleSide,
      clippingPlanes: clipPlanes,
    });

    const hintMat = new THREE.MeshStandardMaterial({
      color: highlightError ? baseColor : 0xa9c1e6,
      metalness: 0.25,
      roughness: 0.45,
      side: THREE.DoubleSide,
      clippingPlanes: clipPlanes,
    });

    geom.clearGroups();
    mesh.faceGroups.forEach((fg) => {
      geom.addGroup(fg.startIndex, fg.count, fg.topoRef === selectedFaceRef ? 1 : fg.topoRef === hintFaceRef ? 2 : 0);
    });

    const solidMesh = new THREE.Mesh(geom, [baseMat, selMat, hintMat]);
    group.add(solidMesh);

    if (mesh.edgeLines.length > 0) {
      const eGeom = new THREE.BufferGeometry();
      eGeom.setAttribute('position', new THREE.Float32BufferAttribute(mesh.edgeLines, 3));
      const eMat = new THREE.LineBasicMaterial({
        color: 0x1f2937,
        clippingPlanes: clipPlanes,
      });
      group.add(new THREE.LineSegments(eGeom, eMat));
    }

    geom.computeBoundingSphere();
    if (geom.boundingSphere && controlsRef.current) {
      controlsRef.current.target.copy(geom.boundingSphere.center);
      controlsRef.current.update();
    }
  }, [mesh, selectedFaceRef, hintFaceRef, sectionEnabled, sectionZ, highlightError]);

  return (
    <div
      ref={containerRef}
      style={{ width: '100%', height: '100%' }}
      aria-label={label}
      data-testid="viewport-3d"
    />
  );
}
