import { Suspense, lazy } from "react";
import { Route, Routes } from "react-router-dom";
import Gate from "./components/Gate";
import Layout from "./components/Layout";
import { Loading } from "./components/Status";
import Account from "./pages/Account";
import Admin from "./pages/Admin";
import Dashboard from "./pages/Dashboard";
import Gpus from "./pages/Gpus";
import Login from "./pages/Login";
import NodeDetail from "./pages/NodeDetail";
import Ports from "./pages/Ports";
import Storage from "./pages/Storage";
import StorageDetail from "./pages/StorageDetail";
import UserDetail from "./pages/UserDetail";
import Users from "./pages/Users";
import WorkloadDetail from "./pages/WorkloadDetail";

// 메뉴얼은 README 본문과 markdown 변환기를 따로 묶어, 대시보드를 처음 열 때 받는 파일에 싣지 않는다. 터미널(xterm)도 같다
const Manual = lazy(() => import("./pages/Manual"));
const Terminal = lazy(() => import("./pages/Terminal"));

/** 로그인 화면만 공개다. 나머지는 문지기(Gate)가 로그인·승인을 확인한 뒤 보인다 (헤더 없는 터미널 창도 그 안에 둔다). */
export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<Gate />}>
        <Route element={<Layout />}>
          <Route path="/" element={<Dashboard />} />
          <Route path="/gpus" element={<Gpus />} />
          <Route path="/nodes/:name" element={<NodeDetail />} />
          <Route path="/users" element={<Users />} />
          <Route path="/users/:username" element={<UserDetail />} />
          <Route path="/workloads/:id" element={<WorkloadDetail />} />
          <Route path="/storage" element={<Storage />} />
          <Route path="/storage/:key" element={<StorageDetail />} />
          <Route path="/ports" element={<Ports />} />
          <Route
            path="/manual"
            element={
              <Suspense fallback={<Loading />}>
                <Manual />
              </Suspense>
            }
          />
          <Route path="/admin" element={<Admin />} />
          <Route path="/account" element={<Account />} />
          <Route path="*" element={<div className="empty">페이지가 없습니다.</div>} />
        </Route>
        <Route
          path="/terminal/:kind/:key"
          element={
            <Suspense fallback={<Loading />}>
              <Terminal />
            </Suspense>
          }
        />
      </Route>
    </Routes>
  );
}
