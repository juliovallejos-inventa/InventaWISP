# Módulo Carros (Control Vehicular, PHP + SQLite) detrás de InventaWISP: misma sesión, usuarios y permisos.
FROM php:8.3-apache
RUN a2enmod rewrite headers && sed -ri 's/AllowOverride None/AllowOverride All/g' /etc/apache2/apache2.conf
COPY iw.ini /usr/local/etc/php/conf.d/zz-inventawisp.ini
COPY sso.php /iw/sso.php
COPY carros.conf /etc/apache2/conf-enabled/carros.conf
