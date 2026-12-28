"use strict";
{
    const id = "echoes/camera";
    const tracks = /*TRACKS*/null;
    const commands = /*COMMANDS*/null;
    const fps = /*FPS*/120;
    const names = /*NAMES*/[];
    let ready = false, cut = -1, elapsed = 0, target = -1, pending = 0;
    const command = new AdvancedfxConCommand((args) => {
        cut = Number(args.argV(1));
        elapsed = 0;
    });
    globalThis[id] = command;
    command.register("echoes_cut", "Change offline camera");
    mirv.events.cViewRenderSetupView.on(id, (e) => {
        const path = tracks[cut];
        if (!path) return;
        const tick = Math.min(elapsed * 64, path.length - 1);
        const i = Math.floor(tick), t = tick - i;
        const a = path[i], b = path[Math.min(i+1, path.length-1)];
        const [x, y, z, tx, ty, tz, fov, roll] = a.map((v,k) => v + (b[k] - v) * t);
        const dx = tx - x, dy = ty - y;
        const degree = 180/Math.PI;
        elapsed += e.absTime > 0 && e.absTime < 0.1 ? e.absTime : 1/fps;
        return {
            x, y, z, fov,
            rX: -Math.atan2(tz - z, Math.hypot(dx, dy)) * degree,
            rY: Math.atan2(dy, dx) * degree,
            rZ: roll
        };
    });
    mirv.events.clientFrameStageNotify.on(id, (e) => {
        if (e.isBefore || e.curStage !== 5 || !mirv.isPlayingDemo()) return;
        if (ready) {
            mirv.exec(target > 0 ? "spec_mode 2; spec_player " + target : "spec_mode 4");
            return;
        }
        const found = [];
        for (let i = 1; i <= 64; ++i) {
            const player = mirv.getEntityFromIndex(i);
            if (!player || !player.isPlayerController() || !player.getSanitizedPlayerName()) continue;
            if (!names.length || names.includes(player.getSanitizedPlayerName().trim())) found.push(i);
        }
        if (!found.length || (names.length && found.length !== 1)) {
            if (++pending === 1000) mirv.exec("quit");
            return;
        }
        if (names.length) target = found[0];
        ready = true;
        for (const cmd of commands) mirv.exec(cmd);
    });
}
