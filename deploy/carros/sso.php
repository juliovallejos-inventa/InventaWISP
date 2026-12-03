<?php
/*
 * Puente InventaWISP -> Control Vehicular (módulo Carros).
 * El proxy solo deja llegar aquí a operadores con sesión en InventaWISP y algún permiso de Carros, y manda su identidad
 * en cabeceras X-Iw-* (las que envíe el navegador se borran en el proxy). Con eso se inicia la sesión del sistema de
 * carros con el mismo usuario y con un rol que tiene exactamente los permisos marcados en InventaWISP.
 * No modifica el código del sistema de carros: al actualizarlo con un ZIP nuevo, este puente sigue igual.
 */
if (PHP_SAPI === 'cli') { return; }
(function () {
    $h = static fn(string $k): string => rawurldecode((string)($_SERVER['HTTP_X_IW_' . $k] ?? ''));
    $usuario = $h('USUARIO');
    $script = basename((string)($_SERVER['SCRIPT_FILENAME'] ?? ''));
    if ($usuario === '') { http_response_code(403); echo 'Ingrese desde InventaWISP.'; exit; }
    $rolIw = $h('ROL');
    if (in_array($script, ['install.php', 'repair.php'], true) || ($script === 'update.php' && $rolIw !== 'admin')) {
        http_response_code(403); echo 'No disponible.'; exit;
    }
    if ($script === 'update.php') { return; }               // el actualizador maneja su propio mantenimiento
    if ($script === 'logout.php') { header('Location: /'); exit; }          // la sesión es la de InventaWISP
    if (in_array($script, ['login.php', 'forgot_password.php'], true)) { header('Location: index.php'); exit; }
    if (($_GET['page'] ?? '') === 'users' || strpos((string)($_GET['route'] ?? ''), 'usuarios') === 0) { header('Location: /ajustes/operadores'); exit; }   // usuarios: en InventaWISP

    $base = '/var/www/html/carros';
    require_once $base . '/includes/functions.php';
    $pdo = db();
    $ahora = date('Y-m-d H:i:s');
    $nombre = $h('NOMBRE') ?: $usuario;
    $correo = $h('CORREO');
    $movil = $h('MOVIL');
    $perms = array_values(array_filter(explode(',', $h('PERMISOS'))));
    sort($perms);

    // mismo usuario: por nombre de usuario, si no por correo o nombre completo (así se conserva su historial)
    $u = null;
    foreach ([['username', $usuario], ['email', $correo], ['full_name', $nombre]] as [$col, $val]) {
        if ($val === '') { continue; }
        $q = $pdo->prepare("SELECT * FROM users WHERE lower($col)=lower(?) LIMIT 1");
        $q->execute([$val]);
        if ($u = $q->fetch()) { break; }
    }

    if ($rolIw === 'admin') {
        $rol = 'admin';
    } else {
        $rol = 'iw_' . preg_replace('/[^0-9]/', '', $h('ID'));
        $r = $pdo->prepare('SELECT id FROM roles WHERE slug=?');
        $r->execute([$rol]);
        $rid = $r->fetchColumn();
        if (!$rid) {
            $pdo->prepare("INSERT INTO roles(name,slug,description,status,is_system,created_at,updated_at) VALUES(?,?,?, 'Activo',0,?,?)")
                ->execute(['InventaWISP · ' . $nombre, $rol, 'Permisos asignados en InventaWISP', $ahora, $ahora]);
            $rid = $pdo->lastInsertId();
        }
        $a = $pdo->prepare('SELECT permission FROM role_permissions WHERE role_id=? ORDER BY permission');
        $a->execute([$rid]);
        if ($a->fetchAll(PDO::FETCH_COLUMN) !== $perms) {
            $pdo->beginTransaction();
            $pdo->prepare('DELETE FROM role_permissions WHERE role_id=?')->execute([$rid]);
            $ins = $pdo->prepare('INSERT INTO role_permissions(role_id,permission) VALUES(?,?)');
            foreach ($perms as $p) { $ins->execute([$rid, $p]); }
            $pdo->commit();
        }
    }

    if (!$u) {
        $pdo->prepare("INSERT INTO users(first_name,last_name,full_name,username,email,phone,password_hash,role,status,created_at,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,'active',?,?)")
            ->execute([$nombre, '', $nombre, $usuario, $correo, $movil, password_hash(bin2hex(random_bytes(24)), PASSWORD_DEFAULT), $rol, $ahora, $ahora]);
        $q = $pdo->prepare('SELECT * FROM users WHERE id=?');
        $q->execute([$pdo->lastInsertId()]);
        $u = $q->fetch();
    } elseif ($u['role'] !== $rol || $u['status'] !== 'active' || (int)$u['password_reset_required'] || (int)$u['first_login_required']) {
        $pdo->prepare("UPDATE users SET role=?, status='active', password_reset_required=0, first_login_required=0, updated_at=? WHERE id=?")
            ->execute([$rol, $ahora, $u['id']]);
    }

    if ((int)($_SESSION['user_id'] ?? 0) !== (int)$u['id']) {
        session_regenerate_id(true);
        $_SESSION['user_id'] = (int)$u['id'];
        $_SESSION['csrf'] = bin2hex(random_bytes(32));
        $pdo->prepare('UPDATE users SET last_login=?, last_ip=? WHERE id=?')->execute([$ahora, substr((string)($_SERVER['REMOTE_ADDR'] ?? ''), 0, 64), $u['id']]);
    }
})();
